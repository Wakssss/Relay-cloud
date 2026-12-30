"""Meaning-First Story-Arc Moment Finder + Cold-Open Scene Picker & 3-Angle Hook Engine for CutVelo.

Provides:
1. Content-format profiling (podcast_interview vs story_commentary vs high_action_short)
   so podcasts get real 34-62s complete story arcs instead of chopped 15s soundbites.
2. Zero-striding overlapping contiguous story chunks across full 1-3 hour episodes so
   no conversation is ever sliced in half or ignored past minute 12.
3. Strict Scene Picker cold-open rules:
   - Never opens on throat-clearing, meta-transitions ("And so...", "That story kind of ends...",
     "Long story short...", "In this video..."), or mid-sentence lead-ins.
   - Scores and anchors openings around the strongest tension, contrast/underdog clash, or payoff anchor.
   - Prioritizes self-contained 2-4s cold opens that make sense without prior context.
   - Deterministically trims leading dead air, pauses, and false starts (word-timed when available).
4. 3-Angle Hook Generation & Validation (shared across Groq, Gemini, and local fallback):
   - Angle 1: Contrast / Underdog hook (spoken, natural, <=12 words, speaker's cadence)
   - Angle 2: Curiosity-Gap hook (teases the payoff conversationally, <=12 words)
   - Angle 3: Contrarian / Identity hook (<=12 words, speaker's original voice)
   - Each angle outputs spoken_hook (<=12w), on_screen_hook (<=6w), and timestamped
     splice_recommendation (e.g., pulling a 2s flash hook from the payoff/tension line
     before resuming the story, without spoiling the full ending).
   - Strictly bans generic AI filler openers ("WAIT FOR IT", "INSANE MOMENT", etc.).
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
    r"regret|afraid|honestly|confess|secret|lie|myth|trap|illusion|wrong\s+about|"
    r"not\s+cut\s+out\s+for|wasn't\s+cut\s+out\s+for|weren't\s+cut\s+out\s+for)\b",
    r"\b(?:because|however|instead|actually|until|suddenly|turned\s+out|which\s+means|that's\s+why)\b",
    r"\b(?:for\s+example|imagine|picture\s+this|think\s+about\s+it|here's\s+what\s+happened|"
    r"remember\s+when|one\s+day|years\s+ago|grew\s+up)\b",
)

# ---------------------------------------------------------------------------
# Scene Picker Rules: Throat-clearing, Meta-transitions, Mid-sentence & False Starts
# ---------------------------------------------------------------------------

_META_TRANSITION_RE = re.compile(
    r"^(?:"
    r"and\s+so\b|so\s+anyway\b|but\s+anyway\b|anyway[s]?\b|"
    r"that\s+story\s+(?:kind\s+of\s+|sort\s+of\s+)?ends?\b|"
    r"that'?s\s+how\s+(?:that|the)\s+story\b|"
    r"(?:to\s+make\s+a\s+)?long\s+story\s+short\b|short\s+story\s+long\b|"
    r"in\s+this\s+video\b|in\s+today'?s\s+(?:video|episode)\b|"
    r"welcome\s+back\b|hey\s+(?:guys|everyone)\b|what'?s\s+up\s+(?:guys|everyone)\b|"
    r"before\s+we\s+(?:start|begin|get\s+into|jump\s+into)\b|"
    r"(?:now\s+)?moving\s+on(?:to)?\b|now\s+onto\b|onto\s+the\s+next\b|"
    r"speaking\s+of\s+which\b|which\s+brings\s+(?:me|us)\s+to\b|"
    r"(?:like|as)\s+i\s+(?:said|was\s+saying|mentioned)\b|"
    r"going\s+back\s+to\b|picking\s+up\s+where\b|on\s+that\s+note\b|"
    r"(?:with\s+)?that\s+being\s+said\b|all\s+that\s+to\s+say\b|"
    r"so\s+basically\b|basically\s+what\s+happened\s+was\b|"
    r"so\s+yeah\b|alright\s+(?:guys|so)\b|today\s+we(?:'re|\s+are)\s+going\s+to\b|"
    r"now\s+that\s+we\b|first[,]?\s+we\s+need\b|next[,]?\s+we\s+need\b|"
    r"up\s+until\s+now\b|let'?s\s+(?:talk\s+about|jump\s+into|get\s+into)\b|"
    r"real\s+quick\s+before\b|hello\s+everyone\b|hi\s+everyone\b|my\s+name\s+is\b|thanks\s+for\s+watching\b"
    r")",
    re.I,
)

_THROAT_CLEARING_TOKEN_RE = re.compile(
    r"^(?:um+|uh+|er+|ah+|hm+|hmm+|huh|yeah|yep|yup|right|okay|ok|alright|well|so|like|"
    r"kind|sort|basically|literally|anyway|anyways|and|but|or|now|then|actually|honestly|"
    r"wait|look|listen|man|bro|dude)$",
    re.I,
)

_THROAT_CLEARING_PREFIX_RE = re.compile(
    r"^(?:"
    r"(?:um+|uh+|er+|ah+|hm+|huh|yeah|yep|right|okay|ok|alright|well|so|like|and|but|or|"
    r"you\s+know|i\s+mean|kind\s+of|sort\s+of|so\s+yeah|and\s+so|so\s+basically|anyway|anyways|"
    r"to\s+be\s+honest|actually\s+wait|hold\s+on)[,\s\-—…]+"
    r")+",
    re.I,
)

_MID_SENTENCE_LEAD_RE = re.compile(
    r"^(?:and|but|or|because|so|then|which|where|while|although|though|yet|nor|plus|also)\b",
    re.I,
)

_UNRESOLVED_CONTEXT_OPEN_RE = re.compile(
    r"^(?:"
    r"that\s+(?:story|part|thing|one|stuff|guy|moment|whole\s+thing|episode|situation)\b|"
    r"(?:it|they|he|she|this)\s+(?:kind\s+of|sort\s+of|just\s+ended|ended\s+up|basically\s+ended|was\s+just\s+like)\b|"
    r"that'?s\s+(?:kind\s+of|sort\s+of|basically|pretty\s+much)\s+(?:how|where|it)\b"
    r")",
    re.I,
)

_FALSE_START_RE = re.compile(
    r"^(?:"
    r"(\b\w+\b)[\s,\-—]+\1\b|"
    r"(?:i|we|he|she|they|it)\s+(?:was|were|am|is|had|just|went|kind\s+of)[\s,\-—]+(?:i\s+mean|no|wait|actually|well)\b|"
    r"(?:wait|no|hold\s+on)[\s,\-—]+(?:i\s+mean|so|well|like)\b"
    r")",
    re.I,
)

# ---------------------------------------------------------------------------
# Contrast / Underdog & Tension / Payoff Anchors
# ---------------------------------------------------------------------------

_CONTRAST_UNDERDOG_RE = re.compile(
    r"\b(?:"
    r"grew\s+up\s+(?:on|in|around|with|poor|broke)|"
    r"tractor|loggers?|farmers?|farm\s+kid|blue\s+collar|trailer\s+park|small\s+town|middle\s+of\s+nowhere|"
    r"not\s+cut\s+out\s+for|wasn'?t\s+cut\s+out\s+for|weren'?t\s+cut\s+out\s+for|"
    r"never\s+supposed\s+to|had\s+no\s+business|didn'?t\s+belong|out\s+of\s+place|"
    r"med\s+school|medical\s+school|pre[\-\s]?med|ap\s+bio|harvard|ivy\s+league|wall\s+street|stanford|"
    r"went\s+from\b.{2,45}\bto\b|"
    r"everyone\s+else\s+(?:was|were|had|thought)|all\s+my\s+friends\b|"
    r"instead\s+of|meanwhile\s+i\b|while\s+i\s+was|unlike\s+everyone|surrounded\s+by|"
    r"dropped\s+out|failed\s+out|walked\s+away\s+from|walked\s+out\s+of|quit\s+my|turned\s+down|"
    r"underdog|chip\s+on\s+my\s+shoulder|nobody\s+from\s+my\b|first\s+in\s+my\s+family|"
    r"versus|vs\.?|opposite\s+of"
    r")\b",
    re.I,
)

_TENSION_ANCHOR_RE = re.compile(
    r"\b(?:"
    r"realized|found\s+out|caught|fired|quit|broke\s+down|almost\s+died|lost\s+everything|"
    r"never\s+told|the\s+day\s+i|the\s+moment\s+i|first\s+time\s+i|stopped\s+pretending|"
    r"truth\s+is|nobody\s+tells\s+you|worst\s+mistake|best\s+decision|refused\s+to|"
    r"couldn'?t\s+believe|had\s+to\s+choose|got\s+rejected|told\s+me\s+i\s+couldn'?t|"
    r"laughed\s+at\s+me|proved\s+them\s+wrong|cost\s+me|ruined|saved\s+my|changed\s+my\s+life|"
    r"regret|mistake|secret|wrong\s+about|trap|illusion|lie|afraid|scared|panic|shocked|"
    r"million|billion|zero\s+dollars|broke|bankrupt|debt|homeless|arrested"
    r")\b",
    re.I,
)

_IDENTITY_CONTRARIAN_RE = re.compile(
    r"\b(?:"
    r"most\s+people\s+think|everyone\s+thinks|everyone\s+told\s+me|people\s+assume|"
    r"nobody\s+talks\s+about|not\s+cut\s+out\s+for|wasn'?t\s+cut\s+out\s+for|"
    r"stopped\s+(?:trying\s+to\s+be|pretending|living)|who\s+i\s+(?:really\s+)?am|"
    r"not\s+who\s+you\s+think|blueprint|wrong\s+path|quitting\s+(?:was|saved)|"
    r"never\s+meant\s+to|supposed\s+to\s+be|actually\s+the\s+opposite|the\s+lie\s+about"
    r")\b",
    re.I,
)

# ---------------------------------------------------------------------------
# Banned Generic AI Filler Openers & Cliche Clickbait
# ---------------------------------------------------------------------------

_BANNED_AI_FILLER_RE = re.compile(
    r"\b(?:"
    r"wait\s+for\s+it|wait\s+until\s+(?:the\s+end|you\s+see|he|she|they)|"
    r"you\s+won'?t\s+believe|won'?t\s+believe\s+what|"
    r"insane\s+(?:moment|clip|story|reveal)|crazy\s+(?:moment|clip|story|reveal)|"
    r"mind\s+blown|watch\s+this|watch\s+(?:till|until)\s+the\s+end|"
    r"stop\s+scrolling|this\s+changed\s+everything|listen\s+closely|"
    r"hear\s+me\s+out|here'?s\s+the\s+thing|did\s+you\s+know|"
    r"the\s+truth\s+will\s+shock\s+you|shock\s+you|nobody\s+expected\s+this|"
    r"game\s+changer|unreal\s+moment|must\s+watch|epic\s+moment|viral\s+moment|"
    r"selected\s+moment|manual\s+cut|you\s+need\s+to\s+hear\s+this|don'?t\s+miss\s+this|"
    r"in\s+this\s+video|long\s+story\s+short|that\s+story\s+kind\s+of\s+ends|"
    r"and\s+so\b|so\s+basically\b|moving\s+on\b"
    r")\b",
    re.I,
)

_DANGLING_TAIL_WORDS = frozenset({
    "a", "an", "the", "to", "of", "in", "on", "for", "with", "from", "into", "at", "by",
    "about", "around", "through", "across", "without", "against", "between", "toward", "towards",
    "before", "after", "under", "over", "and", "or", "but", "so", "if", "when", "while", "because",
    "than", "that", "which", "who", "my", "our", "your", "his", "her", "their", "its", "is", "are",
    "was", "were", "be", "been", "being", "very", "really", "just", "kind", "sort", "as",
    "entire", "whole", "every", "some",
})

_SENT_END_RE = re.compile(r"[.!?][\"'\u201d\u2019)]*$")

HOOK_ANGLE_SPECS = (
    ("contrast_underdog", "Contrast / Underdog"),
    ("curiosity_gap", "Curiosity Gap"),
    ("contrarian_identity", "Contrarian / Identity"),
)
VALID_HOOK_ANGLES = frozenset(k for k, _ in HOOK_ANGLE_SPECS)


def _fmt_ts(sec: float) -> str:
    s = max(0, int(round(float(sec or 0.0))))
    m, r = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{r:02d}" if h else f"{m:02d}:{r:02d}"


def _parse_ts_sec(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        parts = s.split(":")
        if len(parts) in (2, 3):
            try:
                nums = [float(p) for p in parts]
                return nums[0] * 3600 + nums[1] * 60 + nums[2] if len(nums) == 3 else nums[0] * 60 + nums[1]
            except ValueError:
                return None
    return None


def _clean_ascii(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\x20-\x7E]", "", str(text or ""))).strip()


def is_banned_ai_filler(text: str) -> bool:
    clean = _clean_ascii(text)
    if not clean or len(clean) < 4:
        return True
    if _BANNED_AI_FILLER_RE.search(clean):
        return True
    if _META_TRANSITION_RE.search(clean):
        return True
    return False


def trim_to_word_limit(text: str, max_words: int) -> str:
    """Trim text cleanly to at most max_words without leaving dangling articles/prepositions."""
    clean = _clean_ascii(text).strip(" -:;,'\"")
    if not clean:
        return ""
    words = clean.split()
    if len(words) > max_words:
        words = words[:max_words]
    while len(words) > 2 and words[-1].lower().strip(".,?!'\"-:") in _DANGLING_TAIL_WORDS:
        words.pop()
    return " ".join(words).rstrip(",;:-")


def sanitize_on_screen_hook(text: str, max_words: int = 6) -> str:
    """Return a punchy pure-ASCII on-screen text hook (strictly <= 6 words, zero AI filler)."""
    clean = _clean_ascii(text)
    # Strip leading label prefixes like "HOOK:" or "TEXT:"
    clean = re.sub(r"^(?:hook|on[\-\s]?screen|text|title)\s*:\s*", "", clean, flags=re.I)
    clean = clean.replace(":", " ").replace("|", " ")
    clean = _THROAT_CLEARING_PREFIX_RE.sub("", clean).strip(" \"'.,;-")
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean or is_banned_ai_filler(clean):
        return ""
    capped = trim_to_word_limit(clean, max_words=max_words)
    if not capped or is_banned_ai_filler(capped) or len(capped.split()) < 2:
        return ""
    return capped.upper()


def sanitize_spoken_hook(text: str, max_words: int = 12) -> str:
    """Return a natural conversational spoken hook line (strictly <= 12 words, speaker cadence, zero filler)."""
    clean = _clean_ascii(text)
    clean = re.sub(r"^(?:spoken|hook|line)\s*:\s*", "", clean, flags=re.I).strip(" \"'")
    clean = _THROAT_CLEARING_PREFIX_RE.sub("", clean).strip(" ,;:-")
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean or is_banned_ai_filler(clean):
        return ""
    # Preserve natural spoken casing; if LLM returned ALL CAPS, convert gently to sentence case
    if clean.isupper() and len(clean) > 6:
        clean = clean[0].upper() + clean[1:].lower()
        clean = re.sub(r"\bi\b", "I", clean)
        clean = re.sub(r"\bi'([a-z]+)\b", r"I'\1", clean)
        clean = re.sub(r"\bap\s+bio\b", "AP Bio", clean, flags=re.I)
    capped = trim_to_word_limit(clean, max_words=max_words)
    if not capped or is_banned_ai_filler(capped) or len(capped.split()) < 3:
        return ""
    if capped and capped[0].islower():
        capped = capped[0].upper() + capped[1:]
    return capped


def score_opening_line(
    text: str,
    prev_text: str = "",
    next_text: str = "",
    prev_gap: float = 1.0,
) -> dict:
    """Evaluate a candidate clip opening line against CutVelo Scene Picker rules.

    Penalizes throat-clearing, meta-transitions ("And so...", "That story kind of ends...",
    "Long story short...", "In this video..."), mid-sentence lead-ins, unresolved context,
    and false starts. Rewards contrast/underdog clashes, tension anchors, and self-contained
    2-4s cold opens.
    """
    raw = _clean_ascii(text)
    words = raw.split()
    n_words = len(words)
    issues: list[str] = []
    penalty = 0.0

    if n_words < 3:
        issues.append("too_short_fragment")
        penalty += 9.0

    # Check if previous cue left a sentence unfinished with no real pause
    prev_clean = _clean_ascii(prev_text)
    if prev_clean and prev_gap < 0.45 and not _SENT_END_RE.search(prev_clean):
        issues.append("mid_sentence_continuation")
        penalty += 12.0

    # Leading throat-clearing check
    stripped = _THROAT_CLEARING_PREFIX_RE.sub("", raw).strip()
    removed_words = max(0, len(raw.split()) - len(stripped.split()))

    if _META_TRANSITION_RE.search(raw) or (stripped and _META_TRANSITION_RE.search(stripped)):
        issues.append("meta_transition")
        penalty += 16.0

    if _UNRESOLVED_CONTEXT_OPEN_RE.search(raw) or (stripped and _UNRESOLVED_CONTEXT_OPEN_RE.search(stripped)):
        issues.append("unresolved_context")
        penalty += 11.0

    if _FALSE_START_RE.search(raw):
        issues.append("false_start")
        penalty += 8.0

    if removed_words >= 1:
        # Specifically flag leading conjunctions ("And...", "But...", "So...") or vocal fillers ("Um...", "Yeah...")
        if _MID_SENTENCE_LEAD_RE.search(raw):
            issues.append("mid_sentence_lead")
            penalty += 9.5 if removed_words == 1 else 13.0
        else:
            issues.append("throat_clearing")
            penalty += min(13.0, 5.5 + removed_words * 2.5)
    elif _MID_SENTENCE_LEAD_RE.search(raw):
        issues.append("mid_sentence_lead")
        penalty += 8.5

    # Inspect first ~4 seconds (current + immediate next cue) for tension, contrast & self-containment.
    # Weight hits inside the actual opening line at 1.0x and follow-up cue hits at 0.45x so a generic
    # lead-in ("Halfway through class...") cannot steal opening score from a concrete cold open.
    next_clean = _clean_ascii(next_text)
    open_window = f"{raw} {next_clean}".strip()
    c_raw = len(_CONTRAST_UNDERDOG_RE.findall(raw))
    c_nxt = len(_CONTRAST_UNDERDOG_RE.findall(next_clean))
    t_raw = len(_TENSION_ANCHOR_RE.findall(raw))
    t_nxt = len(_TENSION_ANCHOR_RE.findall(next_clean))
    id_raw = len(_IDENTITY_CONTRARIAN_RE.findall(raw))
    id_nxt = len(_IDENTITY_CONTRARIAN_RE.findall(next_clean))

    contrast_score = min(10.0, c_raw * 4.2 + c_nxt * 1.8)
    # Multi-element contrast clash across opening (e.g. tractor/farmers vs AP Bio/med school) creates immediate tension
    clash_tension = 3.2 if (c_raw >= 2 and c_nxt >= 1) else (2.5 if c_raw >= 3 else 0.0)
    tension_score = min(10.0, t_raw * 3.2 + t_nxt * 1.4 + id_raw * 2.5 + id_nxt * 1.0 + clash_tension)

    # Specific numbers/places/vivid claims make a cold open immediately concrete
    concrete_bonus = 0.0
    if re.search(r"\b\d+\b|\b(?:million|billion|thousand|years?\s+old|percent|first\s+time)\b", open_window, re.I):
        concrete_bonus += 2.0
    if "?" in raw and n_words >= 4:
        concrete_bonus += 2.2
    if re.search(r"\b(?:i|we|my|he|she|they)\s+(?:grew|walked|realized|quit|lost|built|found|left|refused|dropped|thought|spent|worked)\b", raw, re.I):
        concrete_bonus += 2.5

    # Self-contained cold open: >= 4 substantive words after stripping fillers, no unresolved context/meta-transition
    substantive_words = [
        w for w in re.findall(r"[A-Za-z0-9']+", stripped)
        if not _THROAT_CLEARING_TOKEN_RE.match(w)
    ]
    bad_open = bool(
        any(tag in issues for tag in ("meta_transition", "unresolved_context", "mid_sentence_continuation", "too_short_fragment"))
        or (len(substantive_words) < 3)
        or (removed_words >= 2 and "throat_clearing" in issues)
        or ("mid_sentence_lead" in issues and contrast_score == 0 and tension_score == 0)
    )
    self_contained = (not bad_open) and len(substantive_words) >= 4

    total = round(contrast_score + tension_score + concrete_bonus + (3.5 if self_contained else -4.0) - penalty, 2)
    return {
        "bad_open": bad_open,
        "self_contained": self_contained,
        "issues": issues,
        "contrast_score": round(contrast_score, 2),
        "tension_score": round(tension_score, 2),
        "total_open_score": total,
        "clean_text": stripped or raw,
    }


def _strip_leading_filler_words(cue: dict) -> tuple[float, str, int]:
    """Using word-level timestamps on a cue, strip leading throat-clearing, meta-transitions,
    false starts, or dangling conjunctions ("And so...", "Um, yeah...", "I was— I mean...").

    Returns (new_start_time, remaining_text, words_stripped).
    """
    words = cue.get("words") or []
    if not words or len(words) < 3:
        return float(cue.get("start") or 0.0), _clean_ascii(cue.get("text") or ""), 0

    toks = [_clean_ascii(w.get("text") or "") for w in words]
    n = len(toks)
    idx = 0

    # Max strip up to half the cue (and never leave fewer than 2 words)
    max_idx = min(n - 2, 7)

    # First check multi-word meta-transition or false-start prefixes
    while idx < max_idx:
        rem_str = " ".join(toks[idx:])
        m_meta = _META_TRANSITION_RE.match(rem_str)
        if m_meta:
            matched_n = len(m_meta.group(0).split())
            if idx + matched_n <= max_idx:
                idx += matched_n
                continue
        m_false = _FALSE_START_RE.match(rem_str)
        if m_false:
            matched_n = max(1, len(m_false.group(0).split()) - 1)
            if idx + matched_n <= max_idx:
                idx += matched_n
                continue
        # Two-word conversational fillers: "you know", "i mean", "kind of", "sort of", "and so"
        if idx + 1 < max_idx:
            pair = f"{toks[idx].strip(',.!?;:-').lower()} {toks[idx + 1].strip(',.!?;:-').lower()}"
            if pair in ("you know", "i mean", "kind of", "sort of", "and so", "so yeah", "so like", "well like", "uh so", "um so", "yeah so", "right so", "okay so", "ok so", "hold on", "like yeah"):
                idx += 2
                continue
        # Single-word filler / throat-clearing / mid-sentence conjunction lead
        tok_low = toks[idx].strip(",.!?;:-—…").lower()
        if tok_low in ("um", "umm", "uh", "uhh", "er", "ah", "hmm", "hm", "huh", "yeah", "yep", "yup", "okay", "ok", "alright", "well", "so", "like", "anyway", "anyways", "and", "but", "or", "right"):
            idx += 1
            continue
        # Immediate word stutter: "I I grew up" or "the the problem"
        if idx + 1 < n and tok_low and tok_low == toks[idx + 1].strip(",.!?;:-—…").lower():
            idx += 1
            continue
        break

    if idx <= 0 or idx >= n:
        first_s = float(words[0].get("start", cue.get("start") or 0.0))
        return max(0.0, first_s - 0.05), _clean_ascii(cue.get("text") or ""), 0

    new_start = max(0.0, float(words[idx].get("start", cue.get("start") or 0.0)) - 0.05)
    rem_text = " ".join(toks[idx:]).strip()
    return new_start, rem_text, idx


def refine_clip_opening(
    cues: list[dict],
    start: float,
    end: float,
    duration: float,
    minimum: float = 10.0,
    audio_energy: dict | None = None,
) -> tuple[float, float, dict]:
    """Surgically clean the opening of a selected clip:
    1. Trim leading dead air & silence pauses before speech starts.
    2. Advance past throat-clearing, meta-transitions ("And so...", "That story kind of ends...",
       "Long story short...", "In this video..."), mid-sentence lead-ins, and false starts.
    3. Snap onto the strongest self-contained tension/contrast cold open within the opening window
       without violating minimum clip duration or slicing mid-word.
    """
    orig_start = max(0.0, float(start))
    end_f = min(float(duration), float(end))
    if not cues or end_f <= orig_start + 2.0:
        return round(orig_start, 3), round(end_f, 3), {
            "trimmed_sec": 0.0,
            "opening_line": "",
            "open_score": {},
            "reasons": [],
        }

    if all(float(cues[k].get("start", 0.0)) <= float(cues[k + 1].get("start", 0.0)) for k in range(len(cues) - 1)):
        ordered = cues
    else:
        ordered = sorted(cues, key=lambda c: float(c.get("start", 0.0)))
    inside_idxs = [
        idx for idx, c in enumerate(ordered)
        if float(c.get("end", 0.0)) > orig_start + 0.12 and float(c.get("start", 0.0)) < end_f - 0.2
    ]
    if not inside_idxs:
        return round(orig_start, 3), round(end_f, 3), {
            "trimmed_sec": 0.0,
            "opening_line": "",
            "open_score": {},
            "reasons": [],
        }

    reasons: list[str] = []
    cur_pos = 0
    max_trim_budget = min(14.0, max(2.5, (end_f - orig_start) - max(4.5, minimum)))
    max_allowed_start = orig_start + max(0.0, max_trim_budget)

    # If the very first overlapping cue actually started BEFORE orig_start (mid-cue cut),
    # prefer advancing to the next clean cue boundary if budget allows.
    first_cue = ordered[inside_idxs[0]]
    if float(first_cue.get("start", 0.0)) < orig_start - 0.35 and len(inside_idxs) > 1:
        nxt = ordered[inside_idxs[1]]
        if float(nxt.get("start", 0.0)) <= max_allowed_start:
            cur_pos = 1
            reasons.append("Skipped mid-cue opening fragment")

    # Step 1: Advance past bad cue-level openings (meta-transitions, throat-clearing, mid-sentence lead-ins)
    while cur_pos + 1 < len(inside_idxs):
        g_idx = inside_idxs[cur_pos]
        cue = ordered[g_idx]
        nxt_cue = ordered[inside_idxs[cur_pos + 1]]
        nxt_start = float(nxt_cue.get("start", 0.0))
        if nxt_start > max_allowed_start or (end_f - nxt_start) < max(4.5, minimum - 1.5):
            break
        prev_cue = ordered[g_idx - 1] if g_idx > 0 else None
        prev_txt = str(prev_cue.get("text") or "") if prev_cue else ""
        prev_gap = (float(cue.get("start", 0.0)) - float(prev_cue.get("end", 0.0))) if prev_cue else 2.0
        sc = score_opening_line(str(cue.get("text") or ""), prev_text=prev_txt, next_text=str(nxt_cue.get("text") or ""), prev_gap=prev_gap)
        if sc["bad_open"]:
            # If the cue has word timings and stripping just its leading filler/stutter words yields a
            # clean, self-contained cold open (e.g. "Yeah, so, I grew up on a tractor..."), keep this cue
            # and let Step 3 snap cleanly to the first substantive word!
            if cue.get("words") and "mid_sentence_continuation" not in sc["issues"]:
                _, rem_txt, stripped_n = _strip_leading_filler_words(cue)
                if stripped_n > 0 and rem_txt:
                    rem_sc = score_opening_line(rem_txt, prev_text="", next_text=str(nxt_cue.get("text") or ""), prev_gap=2.0)
                    if not rem_sc["bad_open"] and rem_sc["self_contained"]:
                        break
            cur_pos += 1
            if "meta_transition" in sc["issues"]:
                reasons.append("Trimmed meta-transition lead-in")
            elif "mid_sentence_continuation" in sc["issues"] or "mid_sentence_lead" in sc["issues"]:
                reasons.append("Trimmed mid-sentence lead-in")
            elif "throat_clearing" in sc["issues"] or "false_start" in sc["issues"]:
                reasons.append("Trimmed throat-clearing/false start")
            else:
                reasons.append("Trimmed weak context-dependent opener")
            continue
        break

    # Step 2: Check if a MUCH stronger contrast/tension cold open sits within the next 6s
    anchor_pos = cur_pos
    g_cur = inside_idxs[cur_pos]
    cur_cue = ordered[g_cur]
    cur_prev = ordered[g_cur - 1] if g_cur > 0 else None
    cur_nxt = ordered[inside_idxs[cur_pos + 1]] if cur_pos + 1 < len(inside_idxs) else None
    cur_sc = score_opening_line(
        str(cur_cue.get("text") or ""),
        prev_text=str(cur_prev.get("text") or "") if cur_prev else "",
        next_text=str(cur_nxt.get("text") or "") if cur_nxt else "",
        prev_gap=(float(cur_cue.get("start", 0.0)) - float(cur_prev.get("end", 0.0))) if cur_prev else 2.0,
    )
    if cur_sc["contrast_score"] < 3.0 and cur_sc["tension_score"] < 3.0:
        best_score = cur_sc["total_open_score"]
        for probe_pos in range(cur_pos + 1, min(len(inside_idxs), cur_pos + 4)):
            p_gidx = inside_idxs[probe_pos]
            p_cue = ordered[p_gidx]
            p_start = float(p_cue.get("start", 0.0))
            if p_start - float(cur_cue.get("start", 0.0)) > 6.5 or p_start > max_allowed_start:
                break
            if (end_f - p_start) < max(6.0, minimum):
                break
            p_prev = ordered[p_gidx - 1] if p_gidx > 0 else None
            p_nxt = ordered[inside_idxs[probe_pos + 1]] if probe_pos + 1 < len(inside_idxs) else None
            p_sc = score_opening_line(
                str(p_cue.get("text") or ""),
                prev_text=str(p_prev.get("text") or "") if p_prev else "",
                next_text=str(p_nxt.get("text") or "") if p_nxt else "",
                prev_gap=(p_start - float(p_prev.get("end", 0.0))) if p_prev else 2.0,
            )
            if p_sc["self_contained"] and (p_sc["contrast_score"] >= 4.0 or p_sc["tension_score"] >= 3.0) and p_sc["total_open_score"] >= best_score + 5.0:
                best_score = p_sc["total_open_score"]
                anchor_pos = probe_pos
                cur_sc = p_sc

    if anchor_pos > cur_pos:
        cur_pos = anchor_pos
        reasons.append("Snapped start to stronger contrast/tension cold open")

    # Step 3: Word-level filler / false-start / dead-air trimming on the chosen opening cue
    chosen_gidx = inside_idxs[cur_pos]
    chosen_cue = ordered[chosen_gidx]
    cue_start = float(chosen_cue.get("start", orig_start))

    if chosen_cue.get("words"):
        new_start, opening_line, stripped_n = _strip_leading_filler_words(chosen_cue)
        if stripped_n > 0:
            reasons.append(f"Trimmed {stripped_n} leading filler word(s)")
    else:
        # Even without word timings, tighten dead air before speech onset
        new_start = max(0.0, cue_start - 0.06)
        opening_line = _clean_ascii(chosen_cue.get("text") or "")

    # Never pull backwards before the previous cue's end or before orig_start - 0.08
    prev_bound = float(ordered[chosen_gidx - 1].get("end", 0.0)) if chosen_gidx > 0 else 0.0
    new_start = max(prev_bound, new_start)

    # Trim dead air if orig_start was >0.18s earlier than speech onset
    if new_start - orig_start >= 0.18 and not reasons:
        reasons.append(f"Trimmed {new_start - orig_start:.1f}s leading dead air")

    # Optional audio_energy silence skip: if the first 0.2-1.5s at new_start is still dead silent
    if audio_energy and isinstance(audio_energy, dict):
        rms = audio_energy.get("rms_db") or []
        hop = float(audio_energy.get("hop_sec") or 0.25)
        med_db = float(audio_energy.get("median_db") or -28.0)
        if rms and hop > 0:
            idx_s = max(0, min(len(rms) - 1, int(new_start / hop)))
            idx_lim = min(len(rms) - 1, int(min(max_allowed_start, new_start + 1.5) / hop))
            if idx_s < idx_lim and rms[idx_s] < med_db - 10.0:
                for k in range(idx_s + 1, idx_lim + 1):
                    if rms[k] >= med_db - 6.0:
                        cand_s = max(new_start, k * hop - 0.05)
                        if (end_f - cand_s) >= max(4.5, minimum - 1.0):
                            new_start = cand_s
                            reasons.append("Trimmed opening silence via audio envelope")
                        break

    # Safety clamp so clip stays valid
    if end_f - new_start < max(4.0, minimum - 2.0):
        new_start = orig_start
        opening_line = _clean_ascii(ordered[inside_idxs[0]].get("text") or "")
        reasons = []

    final_nxt = ordered[inside_idxs[cur_pos + 1]] if cur_pos + 1 < len(inside_idxs) else None
    final_sc = score_opening_line(opening_line, next_text=str(final_nxt.get("text") or "") if final_nxt else "")
    trimmed_sec = round(max(0.0, new_start - orig_start), 2)

    return round(new_start, 3), round(end_f, 3), {
        "trimmed_sec": trimmed_sec,
        "opening_line": opening_line[:180],
        "open_score": final_sc,
        "reasons": list(dict.fromkeys(reasons)),
    }


# ---------------------------------------------------------------------------
# Payoff / Tension Flash-Hook Splice Detector & 3-Angle Hook Generator
# ---------------------------------------------------------------------------

def find_payoff_splice_window(
    cues: list[dict],
    start: float,
    end: float,
    clip_text: str = "",
) -> dict | None:
    """Find the strongest 1.4s-2.4s spoken tension/contrast/payoff quote later in the clip
    (avoiding the final spoiler resolution) to recommend as a 2-second flash hook splice
    before resuming the story at `start`."""
    clip_len = float(end) - float(start)
    if not cues or clip_len < 9.0:
        return None

    inside = [
        c for c in cues
        if float(c.get("start", 0.0)) >= start + 3.2 and float(c.get("end", 0.0)) <= end - 1.0
    ]
    if not inside:
        return None

    # Avoid spoiling the final ~15% (or last 3.2s) of the story when possible
    spoiler_cutoff = max(start + clip_len * 0.55, end - max(3.2, clip_len * 0.16))
    best = None
    best_score = -999.0

    for i in range(len(inside)):
        for span in (1, 2):
            if i + span > len(inside):
                continue
            seg_cues = inside[i : i + span]
            seg_s = float(seg_cues[0].get("start", 0.0))
            seg_e = float(seg_cues[-1].get("end", 0.0))
            dur = seg_e - seg_s
            if dur < 1.15 or dur > 2.65:
                # If single cue is slightly longer than 2.5s and has word timings, slice the sharpest ~2.0s clause
                if span == 1 and dur > 2.65 and seg_cues[0].get("words"):
                    wds = seg_cues[0]["words"]
                    # Try a ~2.0s sub-window from the start or end of the cue
                    sub_w = [w for w in wds if float(w["end"]) - float(wds[0]["start"]) <= 2.3]
                    if len(sub_w) >= 4:
                        seg_s = float(sub_w[0]["start"])
                        seg_e = float(sub_w[-1]["end"])
                        dur = seg_e - seg_s
                        seg_text = " ".join(_clean_ascii(w.get("text") or "") for w in sub_w)
                    else:
                        continue
                else:
                    continue
            else:
                seg_text = " ".join(_clean_ascii(c.get("text") or "") for c in seg_cues).strip()

            if not seg_text or len(seg_text.split()) < 4:
                continue
            op = score_opening_line(seg_text)
            if op["bad_open"]:
                continue

            # Ideal flash hook: ~1.8-2.2s, punchy 5-11 spoken words, high contrast/tension, not the ending spoiler
            w_cnt = len(seg_text.split())
            len_fit = 3.0 if 1.6 <= dur <= 2.3 else 1.0
            word_fit = 2.5 if 5 <= w_cnt <= 11 else 0.5
            spoiler_pen = -5.5 if seg_e > spoiler_cutoff else 2.0
            sc = op["contrast_score"] * 1.4 + op["tension_score"] * 1.3 + op["total_open_score"] * 0.4 + len_fit + word_fit + spoiler_pen
            if sc > best_score:
                best_score = sc
                best = (seg_s, seg_e, seg_text)

    if not best:
        return None

    abs_s, abs_e, quote = best
    # Tighten boundaries slightly (max 2.4s)
    abs_s = max(start + 2.8, abs_s)
    abs_e = min(end - 0.15, max(abs_s + 1.2, min(abs_s + 2.4, abs_e)))
    dur = round(abs_e - abs_s, 2)
    return {
        "strategy": "flash_payoff_splice",
        "source_start": round(abs_s, 2),
        "source_end": round(abs_e, 2),
        "clip_rel_start": round(abs_s - start, 2),
        "clip_rel_end": round(abs_e - start, 2),
        "duration_sec": dur,
        "source_quote": quote[:140],
        "note": f"Pull {dur:.1f}s flash hook from {_fmt_ts(abs_s)}-{_fmt_ts(abs_e)} before resuming at {_fmt_ts(start)}",
    }


def _extract_speaker_anchors(cues: list[dict], start: float, end: float) -> dict:
    """Pull real transcript sentences inside [start, end] grouped by contrast, tension, and identity
    so deterministic hook fallbacks always stay in the speaker's exact voice."""
    inside = [
        c for c in (cues or [])
        if float(c.get("end", 0.0)) > start + 0.05 and float(c.get("start", 0.0)) < end - 0.05
    ]
    full_text = " ".join(_clean_ascii(c.get("text") or "") for c in inside).strip()
    raw_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", full_text) if len(s.strip().split()) >= 4]
    if not raw_sents and inside:
        # Group every 2 cues if punctuation is sparse
        raw_sents = [
            " ".join(_clean_ascii(c.get("text") or "") for c in inside[i : i + 2]).strip()
            for i in range(0, len(inside), 2)
        ]
        raw_sents = [s for s in raw_sents if len(s.split()) >= 4]

    def _clean_sent(s: str) -> str:
        s = _THROAT_CLEARING_PREFIX_RE.sub("", s).strip(" ,;:-")
        return re.sub(r"\s+", " ", s).strip()

    cleaned_sents = [_clean_sent(s) for s in raw_sents]
    cleaned_sents = [s for s in cleaned_sents if s and not is_banned_ai_filler(s) and len(s.split()) >= 4]

    contrast_line = ""
    tension_line = ""
    identity_line = ""
    best_c, best_t, best_id = -1.0, -1.0, -1.0

    for idx, s in enumerate(cleaned_sents):
        c_hits = len(_CONTRAST_UNDERDOG_RE.findall(s))
        t_hits = len(_TENSION_ANCHOR_RE.findall(s))
        id_hits = len(_IDENTITY_CONTRARIAN_RE.findall(s))
        early_bonus = 0.8 if idx <= 2 else 0.0
        mid_bonus = 0.8 if 0 < idx < max(1, len(cleaned_sents) - 1) else 0.0
        if c_hits + early_bonus > best_c:
            best_c = c_hits + early_bonus
            contrast_line = s
        if t_hits + mid_bonus > best_t:
            best_t = t_hits + mid_bonus
            tension_line = s
        if id_hits + (0.6 if idx >= max(0, len(cleaned_sents) - 2) else 0.0) > best_id:
            best_id = id_hits + (0.6 if idx >= max(0, len(cleaned_sents) - 2) else 0.0)
            identity_line = s

    first_line = cleaned_sents[0] if cleaned_sents else ""
    return {
        "first_line": first_line,
        "contrast_line": contrast_line or first_line,
        "tension_line": tension_line or (cleaned_sents[min(1, len(cleaned_sents) - 1)] if cleaned_sents else first_line),
        "identity_line": identity_line or (cleaned_sents[-1] if cleaned_sents else first_line),
        "full_text": full_text,
    }


def _compress_to_on_screen_hook(sentence: str, angle: str) -> str:
    """Distill a real transcript sentence into a sharp <=6-word pure-ASCII on-screen text hook
    preserving concrete nouns/contrast without generic AI filler."""
    clean = _THROAT_CLEARING_PREFIX_RE.sub("", _clean_ascii(sentence))
    # Remove soft conversational hedges so the key tension words shine in <=6 words
    compact = re.sub(
        r"\b(?:kind\s+of|sort\s+of|pretty\s+much|basically|actually|literally|really|very|just|at\s+all|in\s+the\s+middle\s+of)\b",
        "",
        clean,
        flags=re.I,
    )
    compact = re.sub(r"\s+", " ", compact).strip(" ,.;:!?\"'")

    # If the sentence contains a sharp contrast or realization clause, extract its tightest core
    m_not = re.search(r"\b((?:not|wasn'?t|weren'?t)\s+cut\s+out\s+for\s+[\w\s'-]{2,24})", compact, re.I)
    m_grew = re.search(r"\b(grew\s+up\s+(?:on|around|in)\s+(?:a\s+)?[\w'-]+(?:\s+[\w'-]+)?)", compact, re.I)
    m_walk = re.search(r"\b(walked\s+(?:out|away)\s+(?:of|from)\s+[\w\s'-]{2,22})", compact, re.I)
    m_real = re.search(r"\b(?:i\s+)?realized\s+(?:that\s+)?(?:i\s+(?:was|am)\s+)?([\w\s'-]{4,38})", compact, re.I)

    cand = ""
    if angle == "contrast_underdog" and (m_grew or m_not):
        cand = (m_grew or m_not).group(1)
    elif angle == "curiosity_gap" and (m_not or m_real):
        cand = (m_not or m_real).group(1)
    elif angle == "contrarian_identity" and (m_not or m_walk):
        cand = (m_not or m_walk).group(1)
    elif m_not or m_grew or m_walk:
        cand = (m_not or m_grew or m_walk).group(1)
    else:
        # Strip weak "I realized I was / I knew that" prefix if remaining clause is stronger
        tight = re.sub(r"^(?:i\s+(?:realized|knew|thought|felt)\s+(?:that\s+)?(?:i\s+(?:was|am)\s+)?)", "", compact, flags=re.I).strip()
        clauses = [cl.strip(" ,;:-") for cl in re.split(r"[,;—\-]+|\b(?:and|but|then|until|while|because)\b", tight or compact, flags=re.I) if len(cl.strip().split()) >= 2]
        if clauses:
            cand = max(
                clauses,
                key=lambda cl: len(_CONTRAST_UNDERDOG_RE.findall(cl)) * 3
                + len(_TENSION_ANCHOR_RE.findall(cl)) * 2
                + (1 if 3 <= len(cl.split()) <= 6 else 0),
            )
        else:
            cand = tight or compact

    out = sanitize_on_screen_hook(cand, max_words=6)
    if out:
        return out
    return sanitize_on_screen_hook(compact, max_words=6) or "THE TURNING POINT"


def _build_local_angle_fallback(
    angle: str,
    label: str,
    anchors: dict,
    start: float,
    splice_win: dict | None,
) -> dict:
    """Build a speaker-voiced, transcript-grounded hook option when an LLM didn't supply one."""
    if angle == "contrast_underdog":
        src = anchors["contrast_line"] or anchors["first_line"]
        spoken = sanitize_spoken_hook(src, max_words=12) or "I started nowhere near where everyone expected me."
        on_screen = _compress_to_on_screen_hook(src, angle) if src else "WHERE IT ACTUALLY STARTED"
        if splice_win and len(_CONTRAST_UNDERDOG_RE.findall(splice_win.get("source_quote", ""))) > 0:
            splice = dict(splice_win)
        else:
            splice = {
                "strategy": "tight_cold_open",
                "source_start": round(start, 2),
                "source_end": round(start + 2.4, 2),
                "clip_rel_start": 0.0,
                "clip_rel_end": 2.4,
                "duration_sec": 2.4,
                "source_quote": spoken,
                "note": f"Cold open straight on tension line at {_fmt_ts(start)} (zero lead-in)",
            }
    elif angle == "curiosity_gap":
        quote = (splice_win or {}).get("source_quote") or anchors["tension_line"] or anchors["first_line"]
        spoken = sanitize_spoken_hook(quote, max_words=12) or "That one moment flipped the entire path I was on."
        on_screen = _compress_to_on_screen_hook(quote, angle) if quote else "THE TURNING POINT"
        if splice_win:
            splice = dict(splice_win)
        else:
            splice = {
                "strategy": "tight_cold_open",
                "source_start": round(start, 2),
                "source_end": round(start + 2.2, 2),
                "clip_rel_start": 0.0,
                "clip_rel_end": 2.2,
                "duration_sec": 2.2,
                "source_quote": spoken,
                "note": f"Open directly on setup line at {_fmt_ts(start)} without spoiling the ending",
            }
    else:  # contrarian_identity
        src = anchors["identity_line"] or anchors["tension_line"] or anchors["first_line"]
        spoken = sanitize_spoken_hook(src, max_words=12) or "I stopped forcing a path I was never built for."
        on_screen = _compress_to_on_screen_hook(src, angle) if src else "BUILT FOR A DIFFERENT LANE"
        if splice_win:
            splice = dict(splice_win)
        else:
            splice = {
                "strategy": "tight_cold_open",
                "source_start": round(start, 2),
                "source_end": round(start + 2.2, 2),
                "clip_rel_start": 0.0,
                "clip_rel_end": 2.2,
                "duration_sec": 2.2,
                "source_quote": spoken,
                "note": f"Open sharp on identity statement at {_fmt_ts(start)}",
            }

    return {
        "angle": angle,
        "label": label,
        "spoken_hook": spoken,
        "on_screen_hook": on_screen,
        "splice_recommendation": splice,
    }


def normalize_hook_options(
    raw_options,
    cues: list[dict],
    start: float,
    end: float,
    *,
    fallback_hook: str = "",
    idea_type: str = "",
    recommended_angle: str = "",
    sfx_style: str = "whoosh_snap",
) -> dict:
    """Validate and guarantee 3 distinct, speaker-voiced, filler-free hook angles:
      1. contrast_underdog  (spoken <= 12 words, on-screen <= 6 words, splice recommendation)
      2. curiosity_gap      (spoken <= 12 words, on-screen <= 6 words, splice recommendation)
      3. contrarian_identity(spoken <= 12 words, on-screen <= 6 words, splice recommendation)

    Returns a dict with `hook_options`, `selected_hook_angle`, `spoken_hook`,
    `on_screen_hook`, `splice_recommendation`, and `cold_open`.
    """
    clip_len = max(1.0, float(end) - float(start))
    anchors = _extract_speaker_anchors(cues, start, end)
    default_splice = find_payoff_splice_window(cues, start, end, clip_text=anchors["full_text"])

    # Index any LLM-provided raw_options by angle key
    by_angle: dict[str, dict] = {}
    if isinstance(raw_options, list):
        for idx, item in enumerate(raw_options):
            if not isinstance(item, dict):
                continue
            raw_key = str(item.get("angle") or item.get("type") or "").strip().lower().replace("-", "_").replace(" ", "_")
            if "contrast" in raw_key or "underdog" in raw_key:
                key = "contrast_underdog"
            elif "curios" in raw_key or "payoff" in raw_key or "tease" in raw_key:
                key = "curiosity_gap"
            elif "contrar" in raw_key or "identit" in raw_key:
                key = "contrarian_identity"
            elif idx < len(HOOK_ANGLE_SPECS):
                key = HOOK_ANGLE_SPECS[idx][0]
            else:
                continue
            if key not in by_angle:
                by_angle[key] = item

    options: list[dict] = []
    for angle, label in HOOK_ANGLE_SPECS:
        raw = by_angle.get(angle) or {}
        fb = _build_local_angle_fallback(angle, label, anchors, start, default_splice)

        spoken = sanitize_spoken_hook(raw.get("spoken_hook") or raw.get("spoken") or "", max_words=12) or fb["spoken_hook"]
        on_screen = sanitize_on_screen_hook(raw.get("on_screen_hook") or raw.get("on_screen") or raw.get("text_hook") or "", max_words=6)
        if not on_screen and angle == "contrast_underdog" and fallback_hook:
            on_screen = sanitize_on_screen_hook(fallback_hook, max_words=6)
        on_screen = on_screen or fb["on_screen_hook"]

        # Parse splice_recommendation if LLM returned splice_start / splice_end
        splice_rec = None
        sp_s = _parse_ts_sec(raw.get("splice_start"))
        sp_e = _parse_ts_sec(raw.get("splice_end"))
        if sp_s is not None and sp_e is not None:
            try:
                # Accept either absolute source timestamps or clip-relative offsets
                if sp_s < start and sp_e <= clip_len:
                    abs_s = start + sp_s
                    abs_e = start + sp_e
                else:
                    abs_s = sp_s
                    abs_e = sp_e
                rel_s = abs_s - start
                rel_e = abs_e - start
                if rel_s >= 2.5 and rel_e <= clip_len - 0.15 and 1.1 <= (rel_e - rel_s) <= 2.6:
                    sp_dur = round(rel_e - rel_s, 2)
                    sp_note = _clean_ascii(raw.get("splice_note") or "")[:160] or (
                        f"Pull {sp_dur:.1f}s flash hook from {_fmt_ts(abs_s)}-{_fmt_ts(abs_e)} before resuming at {_fmt_ts(start)}"
                    )
                    splice_rec = {
                        "strategy": "flash_payoff_splice",
                        "source_start": round(abs_s, 2),
                        "source_end": round(abs_e, 2),
                        "clip_rel_start": round(rel_s, 2),
                        "clip_rel_end": round(rel_e, 2),
                        "duration_sec": sp_dur,
                        "source_quote": _clean_ascii(raw.get("source_quote") or spoken)[:140],
                        "note": sp_note,
                    }
            except (TypeError, ValueError):
                splice_rec = None

        if splice_rec is None:
            # If LLM explicitly wrote a clean cold-open note (no flash splice), respect it for contrast/contrarian
            raw_note = _clean_ascii(raw.get("splice_note") or "")
            if raw_note and ("cold open" in raw_note.lower() or "start straight" in raw_note.lower() or "no flash" in raw_note.lower()):
                splice_rec = {
                    "strategy": "tight_cold_open",
                    "source_start": round(start, 2),
                    "source_end": round(min(end, start + 2.4), 2),
                    "clip_rel_start": 0.0,
                    "clip_rel_end": round(min(clip_len, 2.4), 2),
                    "duration_sec": round(min(clip_len, 2.4), 2),
                    "source_quote": spoken,
                    "note": raw_note[:160],
                }
            else:
                splice_rec = fb["splice_recommendation"]

        options.append({
            "angle": angle,
            "label": label,
            "spoken_hook": spoken,
            "on_screen_hook": on_screen,
            "splice_recommendation": splice_rec,
        })

    # Choose the strongest default angle
    rec = str(recommended_angle or "").strip().lower()
    if rec not in VALID_HOOK_ANGLES:
        has_strong_contrast = bool(_CONTRAST_UNDERDOG_RE.search(anchors["full_text"]))
        if has_strong_contrast:
            rec = "contrast_underdog"
        elif "contrar" in str(idea_type or "").lower() or _IDENTITY_CONTRARIAN_RE.search(anchors["full_text"]):
            rec = "contrarian_identity"
        else:
            rec = "curiosity_gap"

    return apply_selected_hook_angle(
        {"hook_options": options, "selected_hook_angle": rec},
        rec,
        sfx_style=sfx_style,
    )


def apply_selected_hook_angle(moment_like: dict, angle: str, sfx_style: str = "whoosh_snap") -> dict:
    """Sync top-level hook fields + cold_open splice config from the selected angle in hook_options."""
    options = moment_like.get("hook_options") or []
    chosen = next((o for o in options if o.get("angle") == angle), None) or (options[0] if options else None)
    if not chosen:
        return {}

    splice = chosen.get("splice_recommendation") or {}
    on_screen = sanitize_on_screen_hook(chosen.get("on_screen_hook") or "", max_words=6) or chosen.get("on_screen_hook") or ""
    spoken = sanitize_spoken_hook(chosen.get("spoken_hook") or "", max_words=12) or chosen.get("spoken_hook") or ""

    co_sfx = str(sfx_style or "whoosh_snap").strip().lower()
    if co_sfx not in ("whoosh_snap", "sub_boom", "record_scratch", "none"):
        co_sfx = "whoosh_snap"

    cold_open_cfg = None
    if splice.get("strategy") == "flash_payoff_splice" and splice.get("clip_rel_start") is not None and splice.get("clip_rel_end") is not None:
        cold_open_cfg = {
            "enabled": True,
            "cold_open_start": round(float(splice["clip_rel_start"]), 2),
            "cold_open_end": round(float(splice["clip_rel_end"]), 2),
            "teaser_text": on_screen,
            "sfx_style": co_sfx,
        }
    else:
        # Clean cold open (no prepended flash jump-cut — let the trimmed cold open hit immediately at 0.0s)
        cold_open_cfg = {
            "enabled": False,
            "teaser_text": on_screen,
            "sfx_style": co_sfx,
        }

    return {
        "hook_options": options,
        "selected_hook_angle": chosen["angle"],
        "spoken_hook": spoken,
        "on_screen_hook": on_screen,
        "hook": on_screen or moment_like.get("hook") or "Selected moment",
        "hook_banner_text": on_screen,
        "splice_recommendation": splice,
        "cold_open": cold_open_cfg,
    }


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
    meta_blob = re.sub(r"[_\-]+", " ", f"{filename} {camp_title} {camp_rules}")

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
    """Rank contiguous transcript windows by narrative/contrast/tension density (not cheap clickbait)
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
    hits += min(10, len(_CONTRAST_UNDERDOG_RE.findall(text))) * 3.0
    hits += min(12, len(_TENSION_ANCHOR_RE.findall(text))) * 2.0
    q_cnt = min(10, text.count("?"))
    uniq = len(set(w.casefold().strip(".,?!\"'") for w in words)) / max(1, n_words)
    start_t = float(chunk_cues[0].get("start") or 0.0)
    intro_pen = 0.72 if start_t < 25.0 and len(chunk_cues) > 25 else 1.0
    return ((hits / max(1.0, n_words / 180.0)) + q_cnt * 0.45 + uniq * 14.0) * intro_pen


_PROMPT_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "about", "where",
    "when", "what", "which", "who", "how", "why", "make", "makes", "made", "clip",
    "clips", "video", "videos", "find", "part", "parts", "section", "sections",
    "moment", "moments", "hook", "hooks", "good", "best", "some", "few", "like",
    "want", "give", "show", "talk", "talks", "talking", "said", "says", "please",
    "short", "shorts", "edit", "edits", "cut", "cuts", "they", "them", "their",
    "his", "her", "him", "she", "you", "your", "have", "has", "had", "just",
})


def _extract_prompt_keywords(user_prompt: str) -> list[str]:
    if not user_prompt:
        return []
    tokens = re.findall(r"[a-zA-Z0-9]{3,}", user_prompt.casefold())
    seen: set[str] = set()
    out: list[str] = []
    for tok in tokens:
        if tok in _PROMPT_STOPWORDS or tok.isdigit():
            continue
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out[:20]


def _score_chunk_prompt_overlap(text: str, prompt_keywords: list[str]) -> float:
    if not text or not prompt_keywords:
        return 0.0
    lower = text.casefold()
    score = 0.0
    matched_distinct = 0
    for kw in prompt_keywords:
        # Match exact word or 4+ char prefix stem (e.g. "farm" matches "farming"/"farmers")
        stem = kw[:5] if len(kw) >= 6 else kw
        hits = len(re.findall(r"\b" + re.escape(stem) + r"[a-z0-9]*", lower))
        if hits > 0:
            matched_distinct += 1
            score += min(hits, 6) * 4.5
    score += matched_distinct * 12.0
    return score


def build_story_chunks(
    cues: list[dict],
    duration: float,
    max_chunk_chars: int = 11500,
    overlap_sec: float = 40.0,
    max_chunks: int = 5,
    user_prompt: str = "",
) -> list[dict]:
    """Partition the full transcript into contiguous, zero-skipping, overlapping story windows.

    Every chunk preserves 100% of spoken lines intact (never drops sentences with [::stride]).
    If an episode is 1-3 hours long (> max_chunks windows), selects up to max_chunks windows
    prioritizing strong user_prompt keyword hits first, then covering early / middle / late acts.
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

    prompt_kws = _extract_prompt_keywords(user_prompt)
    full_text = "\n".join(x["line"] for x in lines)
    if len(full_text) <= max_chunk_chars:
        return [{
            "index": 0,
            "start": lines[0]["start"],
            "end": lines[-1]["end"],
            "text": full_text,
            "density": _score_chunk_meaning_density(lines),
            "prompt_overlap": _score_chunk_prompt_overlap(full_text, prompt_kws),
        }]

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
        win_text = "\n".join(x["line"] for x in cur_lines)
        windows.append({
            "index": len(windows),
            "start": cur_lines[0]["start"],
            "end": cur_lines[-1]["end"],
            "text": win_text,
            "density": _score_chunk_meaning_density(cur_lines),
            "prompt_overlap": _score_chunk_prompt_overlap(win_text, prompt_kws),
        })
        if j >= n:
            break
        target_next_start = max(cur_lines[0]["start"] + 30.0, cur_lines[-1]["end"] - overlap_sec)
        next_i = j
        while next_i > i + 1 and lines[next_i - 1]["start"] >= target_next_start:
            next_i -= 1
        i = next_i if next_i > i else j

    if len(windows) <= max_chunks:
        return windows

    chosen_indices: set[int] = set()
    selected: list[dict] = []
    if prompt_kws:
        prompt_ranked = sorted(
            [w for w in windows if w["prompt_overlap"] > 0],
            key=lambda w: (-w["prompt_overlap"], -w["density"]),
        )
        reserve_for_prompt = max(2, max_chunks - 2)
        for w in prompt_ranked[:reserve_for_prompt]:
            chosen_indices.add(w["index"])
            selected.append(w)

    remaining_slots = max_chunks - len(selected)
    if remaining_slots > 0:
        band_size = len(windows) / float(remaining_slots)
        for b in range(remaining_slots):
            lo = int(round(b * band_size))
            hi = max(lo + 1, min(len(windows), int(round((b + 1) * band_size))))
            pool_w = [w for w in windows[lo:hi] if w["index"] not in chosen_indices]
            if not pool_w:
                pool_w = [w for w in windows if w["index"] not in chosen_indices]
            if pool_w:
                best = max(pool_w, key=lambda w: (w["prompt_overlap"] * 0.5 + w["density"]))
                chosen_indices.add(best["index"])
                selected.append(best)

    selected.sort(key=lambda w: w["start"])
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
    user_prompt: str = "",
) -> str:
    """Build a meaning-first, cold-open-enforced prompt with 3 hook angles per clip."""
    ctype = profile["content_type"]
    min_s = profile["min_sec"]
    sw_lo = profile["sweet_lo"]
    sw_hi = profile["sweet_hi"]
    max_s = profile["max_sec"]

    clean_user_prompt = " ".join(str(user_prompt or "").split()).strip()[:500]
    user_prompt_block = ""
    if clean_user_prompt:
        user_prompt_block = (
            "\nUSER CLIP PROMPT (PRIMARY OBJECTIVE — HIGHEST PRIORITY):\n"
            f"The creator specifically asked for: \"{clean_user_prompt}\"\n"
            "- Hunt through this transcript window for the EXACT sections, stories, reactions, debates, or ideas that fulfill the user's description (both literal topic matches and strong semantic/emotional matches).\n"
            "- If this window has NO genuine match for the user's prompt, return `{\"moments\": []}` rather than forcing off-topic filler.\n"
            "- For every returned clip, include `\"prompt_match_score\"` (0-100) and `\"prompt_match_reason\"` (1 short sentence explaining how this section fulfills the user's prompt).\n"
            "- Tailor the 3 hook angles directly to the angle/vibe the user asked for while keeping the speaker's authentic voice.\n\n"
        )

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
            "Judge clips strictly by MEANING, TENSION, CONTRAST, ORIGINALITY, AND COMPLETE STORYTELLING — never shallow buzzwords.\n"
            f"Target clip length: {min_s:.0f}s to {max_s:.0f}s, STRONGLY preferring complete {sw_lo:.0f}–{sw_hi:.0f}s story arcs so the viewer gets the FULL tension, setup, and earned payoff.\n\n"
        )
    elif ctype == "story_commentary":
        role_block = (
            "You are an elite short-form story editor finding complete, high-meaning commentary arcs.\n"
            "Judge moments by DEPTH OF IDEA, CONTRAST, CREATIVE ANGLE, AND COMPLETE PAYOFF.\n"
            f"Target clip length: {min_s:.0f}s to {max_s:.0f}s, strongly preferring complete {sw_lo:.0f}–{sw_hi:.0f}s thought arcs.\n\n"
        )
    else:
        role_block = (
            "You are an elite viral short-form editor optimizing for instant 0–2s tension, contrast, originality, and complete payoff.\n"
            f"Target clip length: {min_s:.0f}s to {max_s:.0f}s (preferring punchy {sw_lo:.0f}–{sw_hi:.0f}s complete beats).\n\n"
        )

    scene_picker_rules = (
        "MANDATORY SCENE PICKER RULES (NON-NEGOTIABLE):\n"
        "1. NEVER open a clip on throat-clearing ('um', 'uh', 'yeah', 'okay', 'well'), meta-transitions ('And so...', 'That story kind of ends...', 'Long story short...', 'In this video...', 'Moving on...', 'Like I said...'), or mid-sentence lead-ins.\n"
        "2. Anchor `start` directly on the strongest TENSION, CONTRAST / UNDERDOG CLASH, or PAYOFF ANCHOR in the transcript (e.g., growing up on a tractor around loggers/farmers vs. realizing you weren't cut out for med school in AP Bio).\n"
        "3. Prioritize SELF-CONTAINED COLD OPENS that make instant sense in the first 2–4 seconds with ZERO prior context.\n"
        "4. Exclude dead air, pauses, and false starts at `start`, and NEVER cut off mid-thought before the conclusion/punchline.\n\n"
    )

    hook_generation_rules = (
        "MANDATORY 3-ANGLE HOOK GENERATION RULES (RETURN ALL 3 ANGLES FOR EVERY CLIP):\n"
        "Anchor the first 3–5 seconds on the core tension/payoff WITHOUT spoiling the full ending.\n"
        "Keep the speaker's ORIGINAL VOICE & natural cadence intact. STRICTLY BAN generic AI filler openers "
        "('WAIT FOR IT', 'YOU WON'T BELIEVE', 'INSANE MOMENT', 'STOP SCROLLING', 'WATCH THIS', 'THIS CHANGED EVERYTHING', 'HEAR ME OUT', 'IN THIS VIDEO').\n"
        "For EACH clip, return `hook_options` with ALL 3 angles:\n"
        "  1. `contrast_underdog` — Contrast / underdog spoken hook (natural, under 12 words, speaker's cadence) + `on_screen_hook` (MAX 6 words, ALL CAPS ASCII, zero emojis/colons).\n"
        "  2. `curiosity_gap` — Curiosity-gap spoken hook (teases the payoff line conversationally without spoiling the ending, under 12 words) + `on_screen_hook` (MAX 6 words, ALL CAPS ASCII).\n"
        "  3. `contrarian_identity` — Contrarian / identity spoken hook (frames the identity clash or challenges the assumption, under 12 words) + `on_screen_hook` (MAX 6 words, ALL CAPS ASCII).\n"
        "For EACH angle, also return `splice_start` and `splice_end` (exact 1.5s–2.4s timestamp from a punchy tension/payoff line >= 3.0s AFTER `start` to flash-splice at 0.0s before resuming the story — OR `null` if a clean cold open at `start` is stronger) plus a 1-line `splice_note`.\n"
        "Set `recommended_hook_angle` to whichever of the 3 angles hits hardest for this clip.\n\n"
    )

    prompt_fields_example = (
        '"prompt_match_score": 96, "prompt_match_reason": "Directly covers the exact moment requested in the user prompt", '
        if clean_user_prompt
        else ""
    )

    return (
        f"{baseline_prompt}"
        f"{role_block}"
        f"{user_prompt_block}"
        f"{scene_picker_rules}"
        f"{hook_generation_rules}"
        f"Transcript window: {window_start:.1f}s to {window_end:.1f}s (full video {total_duration:.1f}s). "
        f"Pick up to {max_picks} distinct, non-overlapping moments strictly inside [{window_start:.1f}, {window_end:.1f}]. "
        "Never invent timestamps outside the transcript.\n"
        f"{camp_block}{scout_block}{excluded_block}\n"
        "Return STRICT JSON only:\n"
        '{"moments": [{"start": 124.5, "end": 172.0, "idea_type": "contrast_underdog", '
        f"{prompt_fields_example}"
        '"recommended_hook_angle": "contrast_underdog", '
        '"story_arc": "Setup: grew up on a tractor around loggers -> Tension: walked into AP Bio for med school -> Payoff: realized he was not cut out for pre-med and built his own lane", '
        '"meaning_score": 94, '
        '"reason": "Strong self-contained underdog contrast opening with earned identity payoff", '
        '"hook_options": ['
        '{"angle": "contrast_underdog", "spoken_hook": "I grew up on a tractor, then sat in AP Bio.", "on_screen_hook": "TRACTOR KID IN AP BIO", "splice_start": null, "splice_end": null, "splice_note": "Clean cold open at 02:04 straight on contrast line"}, '
        '{"angle": "curiosity_gap", "spoken_hook": "Halfway through AP Bio, I knew med school was dead.", "on_screen_hook": "NOT CUT OUT FOR MED SCHOOL", "splice_start": 141.2, "splice_end": 143.3, "splice_note": "Splice 2.1s flash hook from 02:21-02:23 before resuming story at 02:04"}, '
        '{"angle": "contrarian_identity", "spoken_hook": "Walking out of pre-med was the smartest quit I made.", "on_screen_hook": "WALKING OUT OF PRE-MED", "splice_start": 141.2, "splice_end": 143.3, "splice_note": "Flash identity line from 02:21-02:23 then resume story at 02:04"}'
        ']}]}\n\n'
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
    audio_energy: dict | None = None,
    max_results: int = 5,
    user_prompt: str = "",
) -> list[dict]:
    """Validate timestamps, surgically trim dead air / throat-clearing / meta-transitions at start,
    prevent cliffhanger cut-offs, build 3 validated hook angles per clip, deduplicate across chunks,
    and rank by meaning_score + prompt_match_score + cold-open tension/contrast + arc completeness."""
    from studio import trim_cliffhanger_tail

    min_s = float(profile["min_sec"])
    max_s = float(profile["max_sec"])
    sw_lo = float(profile["sweet_lo"])
    sw_hi = float(profile["sweet_hi"])
    scout_count = len((scout_refs or {}).get("items") or [])
    scout_version = int((scout_refs or {}).get("version") or 3)
    clean_user_prompt = " ".join(str(user_prompt or "").split()).strip()[:500]
    prompt_kws = _extract_prompt_keywords(clean_user_prompt)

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

        # 1. Surgically clean the opening (strip dead air, throat-clearing, meta-transitions, mid-sentence lead-ins)
        if cues:
            s, e, open_meta = refine_clip_opening(
                cues, s, e, duration,
                minimum=max(4.0, min_s - 3.0),
                audio_energy=audio_energy,
            )

            # 2. Prevent trailing cliffhangers
            s, e = trim_cliffhanger_tail(
                cues, s, e, duration,
                minimum=max(4.0, min_s - 3.0),
                maximum=min(max_s + 4.0, 180.0),
            )
        else:
            open_meta = {"opening_line": "", "trimmed_sec": 0.0, "reasons": [], "open_score": {"self_contained": True}}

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
        prompt_sc = None
        if clean_user_prompt:
            raw_ps = item.get("prompt_match_score")
            if raw_ps is not None:
                try:
                    prompt_sc = min(100, max(1, int(float(raw_ps))))
                except (TypeError, ValueError):
                    prompt_sc = None
            if prompt_sc is None:
                seg_text = " ".join(
                    str(c.get("text") or "")
                    for c in (cues or [])
                    if float(c.get("end") or 0.0) > s and float(c.get("start") or 0.0) < e
                )
                kw_bonus = min(18.0, _score_chunk_prompt_overlap(seg_text, prompt_kws) * 0.45)
                prompt_sc = min(100, int(round(meaning_sc * 0.85 + kw_bonus)))

        len_bonus = 4.0 if (sw_lo <= clip_len <= sw_hi) else (0.0 if clip_len >= min_s else -6.0)

        # Cold-open quality adjustment: reward strong contrast/tension/self-contained cold opens, penalize residual bad opens
        open_sc = open_meta.get("open_score") or {}
        open_bonus = 0.0
        if open_sc.get("bad_open"):
            open_bonus -= 10.0
        elif open_sc.get("self_contained"):
            open_bonus += 3.0 + min(5.0, float(open_sc.get("contrast_score") or 0.0) * 0.4 + float(open_sc.get("tension_score") or 0.0) * 0.3)

        idea_type = str(item.get("idea_type") or "story_arc").strip()[:40]
        story_arc = str(item.get("story_arc") or "").strip()[:260]
        prompt_match_reason = str(item.get("prompt_match_reason") or "").strip()[:260]
        raw_fallback_hook = str(item.get("on_screen_hook") or item.get("hook") or item.get("title") or "").strip()
        raw_reason = str(item.get("reason") or prompt_match_reason or f"{provider_label} pick").strip()[:360]
        if prompt_match_reason and prompt_match_reason.lower() not in raw_reason.lower():
            raw_reason = f"{prompt_match_reason} — {raw_reason}"[:380]
        trim_notes = open_meta.get("reasons") or []
        if trim_notes:
            raw_reason = f"{raw_reason} [{'; '.join(trim_notes[:2])}]"
        full_reason = f"{raw_reason} ({story_arc})" if story_arc and story_arc.lower() not in raw_reason.lower() else raw_reason

        # 3. Validate & guarantee all 3 speaker-voiced, filler-free hook angles + splice recommendations
        hook_bundle = normalize_hook_options(
            item.get("hook_options"),
            cues,
            s,
            e,
            fallback_hook=raw_fallback_hook,
            idea_type=idea_type,
            recommended_angle=str(item.get("recommended_hook_angle") or item.get("selected_hook_angle") or ""),
            sfx_style=str(item.get("cold_open_sfx") or "whoosh_snap"),
        )

        # If LLM supplied explicit legacy cold_open_start/end and no flash splice was set, keep it if valid
        if (
            not (hook_bundle.get("cold_open") or {}).get("enabled")
            and item.get("cold_open_start") is not None
            and item.get("cold_open_end") is not None
        ):
            try:
                co_s_rel = float(item["cold_open_start"]) - s
                co_e_rel = float(item["cold_open_end"]) - s
                if co_s_rel >= 2.5 and co_e_rel <= clip_len - 0.15 and 1.1 <= (co_e_rel - co_s_rel) <= 2.6:
                    co_sfx = str(item.get("cold_open_sfx") or "whoosh_snap").strip().lower()
                    if co_sfx not in ("whoosh_snap", "sub_boom", "record_scratch"):
                        co_sfx = "whoosh_snap"
                    safe_teaser = sanitize_on_screen_hook(item.get("cold_open_text") or "", max_words=6) or hook_bundle["on_screen_hook"]
                    hook_bundle["cold_open"] = {
                        "enabled": True,
                        "cold_open_start": round(co_s_rel, 2),
                        "cold_open_end": round(co_e_rel, 2),
                        "teaser_text": safe_teaser,
                        "sfx_style": co_sfx,
                    }
            except (TypeError, ValueError):
                pass

        combined_rank_score = (
            (prompt_sc * 0.62 + meaning_sc * 0.38) if prompt_sc is not None else float(meaning_sc)
        ) + len_bonus + open_bonus

        entry = {
            "_sort_score": combined_rank_score,
            "id": uuid.uuid4().hex,
            "start": round(s, 3),
            "end": round(e, 3),
            "hook": hook_bundle["on_screen_hook"],
            "on_screen_hook": hook_bundle["on_screen_hook"],
            "spoken_hook": hook_bundle["spoken_hook"],
            "hook_banner_text": hook_bundle["on_screen_hook"],
            "selected_hook_angle": hook_bundle["selected_hook_angle"],
            "hook_options": hook_bundle["hook_options"],
            "splice_recommendation": hook_bundle["splice_recommendation"],
            "opening_line": open_meta.get("opening_line") or "",
            "opening_trimmed_sec": open_meta.get("trimmed_sec") or 0.0,
            "title": hook_bundle["on_screen_hook"][:90],
            "reason": f"{provider_label}: {full_reason[:400]}",
            "story_arc": story_arc,
            "idea_type": idea_type,
            "content_type": profile["content_type"],
            "score": int(round(prompt_sc * 0.5 + meaning_sc * 0.5)) if prompt_sc is not None else meaning_sc,
            "meaning_score": meaning_sc,
            "hook_score": max(1, min(10, round((meaning_sc + max(0.0, open_bonus)) / 10))),
            "dopamine_score": meaning_sc,
            "retention_hook_type": str(item.get("retention_hook_type") or hook_bundle["selected_hook_angle"])[:40],
            "cold_open": hook_bundle["cold_open"],
            "ending_review_required": True,
            "campaign_matches": [],
            "feedback": "unreviewed",
            "crop_x": 50,
            "editing_approach": editing_approach,
            "ai_generated_suggestion": True,
            "scout_referenced": scout_count,
            "scout_version": scout_version,
        }
        if clean_user_prompt:
            entry["prompt_query"] = clean_user_prompt
            entry["prompt_match_score"] = prompt_sc
            if prompt_match_reason:
                entry["prompt_match_reason"] = prompt_match_reason
        if isinstance(item.get("render_recipe"), dict):
            entry["render_recipe"] = dict(item["render_recipe"])
        if item.get("visual_note"):
            entry["visual_note"] = str(item["visual_note"])[:220]
        if item.get("hook_strategy"):
            entry["hook_strategy"] = str(item["hook_strategy"])[:60]

        parsed.append(entry)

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
    audio_energy: dict | None = None,
    baseline_prompt: str = "",
    provider_label: str = "AI",
    editing_approach: str = "groq_ai",
    max_chunk_chars: int = 11500,
    max_chunks: int = 5,
    max_results: int = 5,
    user_prompt: str = "",
    profile_override: dict | None = None,
) -> list[dict]:
    """Run zero-striding full-story chunked AI moment discovery across the entire episode."""
    profile = dict(profile_override) if isinstance(profile_override, dict) else detect_content_profile(
        cues, duration, campaign=campaign, filename=filename, scout_refs=scout_refs
    )
    chunks = build_story_chunks(
        cues,
        duration,
        max_chunk_chars=max_chunk_chars,
        overlap_sec=40.0,
        max_chunks=max_chunks,
        user_prompt=user_prompt,
    )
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
            user_prompt=user_prompt,
        )
        res = call_llm_fn(prompt)
        return (res.get("moments") or []) if isinstance(res, dict) else []

    all_raw: list[dict] = []
    if len(chunks) == 1:
        all_raw.extend(_eval_chunk(chunks[0]))
    else:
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
        audio_energy=audio_energy,
        max_results=max_results,
        user_prompt=user_prompt,
    )
