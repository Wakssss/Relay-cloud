"""Editorial & hook-driven title generator grounded strictly in clip transcript and metadata."""
import re
import uuid

_FILLER_LEAD = re.compile(
    r"^(?:(?:so|well|okay|ok|alright|basically|literally|honestly|actually|anyway|like|um|uh|you know|i mean|and|but|or)[,\s]+)+",
    re.I,
)
_ORPHAN_LEAD = re.compile(r"^(?:of|for|with|from|into|onto|than|then)\s+", re.I)
_HOOK_WORDS = re.compile(
    r"\b(why|what|wait|how|never|secret|finally|wrong|crazy|insane|truth|mistake|nobody|stop|best|worst|imagine|unexpected|twist|leak|banned|spoil|crash|sue|uber|club|goal|money|car|fight|chat)\b",
    re.I,
)
_WEAK_ONLY = re.compile(
    r"^(?:okay|ok|wait|hold on|let'?s see|yeah|yes|no|bro|man|chat|bruh|oh|uh|um|what|why|huh|right|sure|alright|come on|let'?s go)[,!.\s?]*$",
    re.I,
)
_DANGLING_END = {
    "a", "an", "the", "to", "of", "in", "on", "for", "with", "from", "into", "at", "by", "about",
    "and", "or", "but", "so", "if", "when", "while", "because", "than", "that", "which", "who",
    "i", "we", "you", "he", "she", "they", "my", "our", "your", "his", "her", "their", "its",
    "am", "is", "are", "was", "were", "be", "been", "being", "going", "just", "very", "really",
    "can", "will", "would", "could", "should", "must", "may", "might",
    "have", "has", "had", "do", "does", "did", "not", "don't", "won't", "can't", "didn't",
    "what", "where", "how",
}
_CAMPAIGN_ADMIN_WORDS = re.compile(
    r"\b(?:clipping|clippers?|campaign|bounty|challenge|contest|program|official|clips?)\b",
    re.I,
)
_KNOWN_TOPICS = [
    "GTA 6", "GTA VI", "GTA 5", "GTA V", "Grand Theft Auto VI", "Grand Theft Auto",
    "Minecraft", "Roblox", "Fortnite", "Valorant", "Call of Duty", "Warzone",
    "Apex Legends", "CS2", "EA FC", "FIFA", "NBA 2K", "UFC", "F1", "Elden Ring",
    "League of Legends", "Overwatch", "Marvel Rivals", "PUBG", "Rocket League",
]
_PROFANITY_PATTERNS = [
    (re.compile(r"\bmotherfuck(?:er|ers|ing|in|ed|s)?\b", re.I), "m*****f***"),
    (re.compile(r"\bfuck(?:er|ers|ing|in|ed|s)?\b", re.I), "f***"),
    (re.compile(r"\bbitch(?:es|ing|ed|y)?\b", re.I), "b****"),
    (re.compile(r"\bshit(?:ty|ting|ted|s)?\b", re.I), "s***"),
    (re.compile(r"\basshole(?:s)?\b", re.I), "a******"),
]
_SMALL_TITLE_WORDS = {
    "a", "an", "the", "and", "or", "but", "for", "nor", "on", "at", "to", "from", "by", "in", "of", "as", "with", "into",
}
_TOPIC_STOP = {
    "the", "and", "for", "that", "this", "with", "from", "into", "your", "what", "when", "where", "have",
    "just", "like", "know", "mean", "yeah", "okay", "right", "here", "there", "they", "them", "then",
    "than", "about", "going", "gonna", "wanna", "gotta", "really", "actually", "literally", "wait",
    "bro", "man", "guys", "dude", "chat", "shoot", "alright", "come", "look", "want", "need", "think",
    "make", "take", "give", "said", "says", "doing", "done", "good", "baby", "thing", "stuff", "something",
    "anything", "nothing", "somebody", "anybody", "nobody", "would", "could", "should", "will", "cant",
    "dont", "didnt", "isnt", "wasnt", "werent", "youre", "theyre", "thats", "whats", "heres", "theres",
    "fuck", "fucking", "motherfuck", "bitch", "shit", "ass", "damn", "hell",
}


def _fix_spacing(text):
    text = re.sub(r"\s+([?.!,;:])", r"\1", text)
    text = re.sub(r"\b([a-zA-Z]+)\s+'\s*([a-zA-Z]+)\b", r"\1'\2", text)
    text = re.sub(r"\b(\w+(?:\s+\w+)?)\s+\1\b", r"\1", text, flags=re.I)
    text = re.sub(r"\bi\b", "I", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def _profanity_count(text):
    return sum(len(pat.findall(text)) for pat, _ in _PROFANITY_PATTERNS)


def censor_profanity(text):
    out = text
    for pat, repl in _PROFANITY_PATTERNS:
        out = pat.sub(repl, out)
    return out


_PROPER_NAMES = {
    "gta": "GTA", "vi": "VI", "iv": "IV", "v": "V", "pc": "PC", "ai": "AI", "tv": "TV",
    "pov": "POV", "npc": "NPC", "irl": "IRL", "fps": "FPS", "tos": "TOS", "vip": "VIP",
    "ceo": "CEO", "usa": "USA", "uk": "UK", "ufc": "UFC", "nba": "NBA", "nfl": "NFL",
    "wwe": "WWE", "fifa": "FIFA", "f1": "F1", "cs2": "CS2", "cod": "COD", "pubg": "PUBG",
    "youtube": "YouTube", "twitch": "Twitch", "tiktok": "TikTok", "instagram": "Instagram",
    "uber": "Uber", "roblox": "Roblox", "minecraft": "Minecraft", "fortnite": "Fortnite",
    "valorant": "Valorant", "warzone": "Warzone", "apex": "Apex", "elden": "Elden",
    "kreekcraft": "KreekCraft", "ishowspeed": "IShowSpeed", "speed": "Speed", "mrbeast": "MrBeast",
    "playstation": "PlayStation", "xbox": "Xbox", "nintendo": "Nintendo", "iphone": "iPhone",
    "grand": "Grand", "theft": "Theft", "auto": "Auto",
}


def _sentence_case(text, proper_nouns=None):
    """Natural sentence case: lowercase normal words, preserve first word, 'I', acronyms, and proper names."""
    extra_proper = {}
    for item in (proper_nouns or []):
        for tok in re.findall(r"[A-Za-z0-9']+", str(item or "")):
            if tok:
                extra_proper[tok.lower()] = tok

    words = text.split()
    out = []
    cap_next = True
    for idx, raw in enumerate(words):
        # Preserve hashtags untouched
        if raw.startswith("#"):
            out.append(raw)
            cap_next = False
            continue
        m = re.match(r"^([^A-Za-z0-9']*)([A-Za-z0-9'-]+)([^A-Za-z0-9']*)$", raw)
        if not m:
            out.append(raw)
            if raw.endswith(("?", "!", ":", "|", "—")):
                cap_next = True
            continue
        lead, core, trail = m.groups()
        low = core.lower()
        base_core = core.split("'")[0]
        base_low = base_core.lower()
        poss = core[len(base_core):]

        if low in ("i", "i'm", "i'd", "i'll", "i've"):
            fixed = "I" + core[1:].lower()
        elif core.isupper() and len(core) >= 2 and core.isalpha():
            # Preserve true acronyms like GTA, NPC, POV, IRL
            fixed = core
        elif "-" not in base_core and any(ch.isupper() for ch in base_core[1:]):
            # Preserve CamelCase names like KreekCraft, IShowSpeed, YouTube (but not hyphenated words like Mid-Mission)
            fixed = base_core + poss.lower()
        elif base_low in extra_proper:
            fixed = extra_proper[base_low] + poss.lower()
        elif base_low in _PROPER_NAMES and not (base_low in ("grand", "theft", "auto") and "grand theft auto" not in text.lower()):
            fixed = _PROPER_NAMES[base_low] + poss.lower()
        elif cap_next or idx == 0:
            fixed = core[:1].upper() + core[1:].lower()
        else:
            fixed = core.lower()

        out.append(f"{lead}{fixed}{trail}")
        cap_next = trail.endswith(("?", "!", ":", "|", "—")) or raw.endswith(("?", "!", ":", "|", "—"))
    return " ".join(out)


def clean_campaign_context(raw_title, limit=32):
    if not raw_title:
        return ""
    part = raw_title.split(" - ")[-1]
    part = _CAMPAIGN_ADMIN_WORDS.sub("", part)
    part = _fix_spacing(part).strip(" ,;:-|")
    if len(part) > limit:
        part = part[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-|")
    return part


def extract_context(clip):
    """Extract clean creator name and game/topic context from campaign or filename."""
    campaign = (clip.get("studio_provenance") or {}).get("campaign") or {}
    context = clean_campaign_context(campaign.get("title", ""), 40)
    filename = str(clip.get("filename") or "")

    creator = ""
    topic = ""

    if context:
        matched_topic = None
        for known in _KNOWN_TOPICS:
            m = re.search(rf"\b{re.escape(known)}\b", context, re.I)
            if m:
                matched_topic = known
                rem = _fix_spacing(context[: m.start()] + " " + context[m.end() :]).strip(" ,;:-|")
                if rem:
                    creator = rem
                break
        if matched_topic:
            topic = matched_topic
        else:
            topic = context

    if not creator and filename:
        stem = re.sub(r"^clip-", "", filename, flags=re.I)
        stem = re.sub(r"\.[a-z0-9]{2,5}$", "", stem, flags=re.I)
        parts = [p for p in re.split(r"[_\-\s]+", stem) if p]
        if parts and re.match(r"^[A-Z][A-Za-z0-9]{2,20}$", parts[0]) and parts[0].lower() not in {"video", "clip", "final", "stream", "vod", "part", "day"}:
            creator = parts[0]
        if not topic:
            for known in _KNOWN_TOPICS:
                if re.search(re.escape(known.replace(" ", "")), stem.replace("_", "").replace(" ", ""), re.I):
                    topic = known
                    break

    return {
        "creator": creator,
        "topic": topic,
        "context": context or (" ".join(x for x in (creator, topic) if x)).strip(),
    }


def _strip_cta_and_tags(text, campaign=None):
    if not text:
        return ""
    out = re.sub(r"(?<!\w)#[\w]+", "", text)
    if campaign:
        for req in campaign.get("required_phrases") or []:
            if req:
                out = re.sub(re.escape(req), "", out, flags=re.I)
        for rule in campaign.get("rules") or []:
            for m in re.finditer(r'include\s+["\']([^"\']{4,120})["\']', str(rule), re.I):
                out = re.sub(re.escape(m.group(1)), "", out, flags=re.I)
    out = re.sub(
        r"\bwatch\s+\w+(?:\s+\w+)?\s+on\s+(?:youtube|twitch|kick|tiktok)(?:\s+and\s+(?:youtube|twitch|kick|tiktok))?\b",
        "",
        out,
        flags=re.I,
    )
    return _fix_spacing(out).strip(" ,;:-|")


def is_incomplete_fragment(text):
    cleaned = _fix_spacing(text).strip(" ,;:-")
    if not cleaned:
        return True
    if _WEAK_ONLY.match(cleaned):
        return True
    words = re.findall(r"[A-Za-z0-9']+", cleaned)
    if len(words) < 3:
        return True
    last = words[-1].lower()
    if last in _DANGLING_END and not cleaned.endswith(("?", "!")):
        return True
    if _ORPHAN_LEAD.match(cleaned):
        return True
    return False


def clean(text, limit=90, censor=True):
    text = re.sub(r"(?<!\w)#[\w]+", "", str(text or ""))
    text = _fix_spacing(text).strip(" ,;:-")
    text = re.sub(r"^my roommate and we\b", "We", text, flags=re.I)
    stripped = _FILLER_LEAD.sub("", text).strip(" ,;:-")
    if len(stripped.split()) >= 3:
        text = stripped
    if censor:
        text = censor_profanity(text)
    if len(text) > limit:
        cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
        words = cut.split()
        while len(words) > 3 and words[-1].lower().strip(".,!?") in _DANGLING_END:
            words.pop()
        text = " ".join(words).rstrip(" ,;:-")
    text = re.sub(r"\.+$", "", text).strip()
    return text[:1].upper() + text[1:] if text else ""


def stitch_sentences(cues):
    """Join short 3-4 word timed cues into complete spoken sentences."""
    sentences = []
    buf = []
    start = 0.0
    prev_end = None

    def flush():
        nonlocal buf
        if not buf:
            return
        joined = _fix_spacing(" ".join(buf))
        for piece in re.split(r"(?<=[.!?])\s+", joined):
            piece = piece.strip()
            if piece:
                sentences.append((piece, round(start, 2)))
        buf = []

    for cue in cues or []:
        t = _fix_spacing(cue.get("text", ""))
        if not t:
            continue
        c_start = float(cue.get("start", 0.0))
        c_end = float(cue.get("end", c_start))
        if buf and prev_end is not None and (c_start - prev_end) >= 0.75:
            flush()
        if not buf:
            start = c_start
        buf.append(t)
        prev_end = c_end
        joined_now = " ".join(buf)
        if re.search(r"[.!?]$", t) or len(joined_now) >= 95:
            flush()
    flush()
    return sentences


def opening_sentence(cues, max_chars=90):
    """Return a clean, complete opening hook sentence from a clip's cues."""
    for text, _ in stitch_sentences(cues):
        candidate = clean(text, max_chars)
        if not is_incomplete_fragment(candidate) and len(candidate) >= 12:
            return candidate
    if cues:
        joined = _fix_spacing(" ".join(c.get("text", "") for c in cues[:4]))
        return clean(joined, max_chars)
    return ""


def _third_person_pronouns(phrase):
    """Shift 1st-person possessive/object pronouns for 3rd-person descriptive titles."""
    out = re.sub(r"\bmy\b", "his", phrase, flags=re.I)
    out = re.sub(r"\bmyself\b", "himself", out, flags=re.I)
    out = re.sub(r"\bme\b", "him", out, flags=re.I)
    return _fix_spacing(out)


def _trim_clause(phrase, max_words=8):
    phrase = _fix_spacing(phrase).strip(" ,;:.!?-")
    words = phrase.split()[:max_words]
    while len(words) > 2 and words[-1].lower().strip(".,!?") in _DANGLING_END:
        words.pop()
    return " ".join(words).strip(" ,;:.!?-")


def _describe_events(full_text, sentences, ctx):
    """Build curiosity-hook and highlight-focused Shorts titles grounded strictly in the clip."""
    creator = ctx["creator"]
    topic = ctx["topic"]
    who = creator or "He"
    who_poss = f"{creator}'s" if creator else "His"
    in_topic = f" in {topic}" if topic else ""
    topic_adj = f"{topic} " if topic else ""
    low = full_text.lower()
    first_time = sentences[0][1] if sentences else 0.0

    results = []  # (priority, title, basis, source_time)

    proper = [x for x in (creator, topic) if x]

    def emit(priority, title, basis, at=first_time):
        t = _sentence_case(clean(title, 82), proper_nouns=proper)
        if t and not is_incomplete_fragment(t) and len(t) >= 12:
            results.append((priority, t, basis, at))

    # 1. Chat dare / wild stream request ("you want me to <X>" / "do a <X> stream")
    m = re.search(r"you want me to ([a-z0-9'\s]{4,55}?)(?:[.!?]|$|\bfor\b|\bon\b)", full_text, re.I)
    if m:
        action = _trim_clause(_third_person_pronouns(m.group(1)), 7)
        if action:
            on_stream = " on Stream" if re.search(r"\b(?:stream|live)\b", low) else ""
            emit(99, f"Chat Really Told {who} to {action}?!", "Curiosity hook")
            emit(95, f"Wait Until You Hear What Chat Asked {who} to Do{on_stream}", "Curiosity hook")
            emit(90, f"Chat Wants {who} to {action}{on_stream}", "Short highlight")
            emit(84, f"{who} Couldn't Believe Chat's Wild Stream Idea", "Short highlight")

    # 2. Hiding chat / avoiding spoilers
    if re.search(r"\bspoil", low) and re.search(r"\b(chat|screen)\b", low):
        emit(99, f"Why {who} Refuses to Show Chat{in_topic}", "Curiosity hook")
        emit(95, f"The Real Reason {who} Hid Chat on Screen{in_topic}", "Curiosity hook")
        emit(90, f"Why {who} Keeps Chat Off Screen to Avoid Spoilers", "Short highlight")
        emit(84, f"How {who} Stops {topic_adj}Spoilers Live on Stream", "Curiosity hook")

    # 3. Ban panic / TOS scare
    if re.search(r"\b(?:get|got)\s+banned\b", low):
        emit(99, f"Did {who} Just Get Banned Live{in_topic}?!", "Curiosity hook")
        emit(95, f"The Moment {who} Thought He Got Banned{in_topic}", "Short highlight")
        emit(90, f"{who} Panics Thinking He Almost Got Banned{in_topic}", "Short highlight")
        emit(84, f"{who} Almost Lost Everything Live{in_topic}", "Curiosity hook")

    # 4. Car crash + sue / wild advice
    if re.search(r"\bcar crash\b", low) and re.search(r"\b(sue|hurt)\b", low):
        emit(99, f"Never Take Car Crash Advice From {who}", "Curiosity hook")
        emit(95, f"{who_poss} Most Unhinged Car Crash Advice for Chat", "Short highlight")
        emit(90, f"Wait Until You Hear {who_poss} Car Crash Advice", "Curiosity hook")
        emit(84, f"{who} Gives Chat Wild Car Crash Advice{in_topic}", "Short highlight")
    elif re.search(r"\bsue them\b", low):
        emit(95, f"{who_poss} Wildest Take on When You Can Sue", "Curiosity hook")
        emit(90, f"Wait — Why Does {who} Say You Can Sue Them?", "Curiosity hook")
        emit(84, f"{who} Jokes About Why You Can Sue Them{in_topic}", "Short highlight")

    # 5. Asking chat their favorite / dream X ("chat, what's your favorite <X>" / "one <X> for free")
    m_fav = re.search(r"favorite (?:kind of )?([a-z0-9'\s]{2,30}?)(?: in real life|[.!?]|$)", full_text, re.I)
    m_free = re.search(r"have one ([a-z]{2,20}) for free", full_text, re.I)
    if m_fav or m_free:
        noun = _trim_clause((m_fav.group(1) if m_fav else m_free.group(1)), 4)
        if noun:
            emit(98, f"What Free Dream {noun} Would You Pick?", "Curiosity hook")
            emit(94, f"If You Got One {noun} for Free, Which Would You Pick?", "Curiosity hook")
            emit(89, f"{who} Asks Chat What Dream {noun} They'd Pick for Free", "Short highlight")
            emit(83, f"{who} Starts a Dream {noun} Debate With Chat{in_topic}", "Short highlight")

    # 6. Calling an Uber / heading home
    is_gaming = bool(topic and any(k.lower() in topic.lower() for k in _KNOWN_TOPICS)) or bool(re.search(r"\b(mission|game|gta|stream|chat|npc)\b", low))
    if re.search(r"\buber\b", low):
        if is_gaming:
            emit(99, f"{who} Really Called an Uber Mid-Mission{in_topic}?!", "Short highlight")
            emit(95, f"Why Did {who} Try to Call an Uber{in_topic}?", "Curiosity hook")
            emit(90, f"{who} Just Tried Calling an Uber Home{in_topic}", "Short highlight")
            emit(84, f"Bro Really Called an Uber Mid-Mission{in_topic}", "Short highlight")
        else:
            emit(95, f"Why Did {who} Try to Call an Uber?", "Curiosity hook")
            emit(90, f"{who} Just Tried Calling an Uber Home", "Short highlight")

    # 7. Saving money / hitting the next goal
    if re.search(r"\b(?:savings|next goal|put the money)\b", low):
        emit(98, f"Did {who} Finally Pull Off the Savings Goal{in_topic}?!", "Curiosity hook")
        emit(94, f"The Moment {who} Hit the Next Savings Goal{in_topic}", "Short highlight")
        emit(89, f"{who} Finally Saved Up Enough{in_topic}", "Short highlight")
        emit(83, f"{who} Locks In the Next Goal{in_topic}", "Short highlight")

    # 8. Unexpected twist / going to the club / meeting someone
    m_go = re.search(r"\bgoing to the ([a-z]{3,18})\b", low)
    if m_go and re.search(r"\b(wait|meeting|riverbank|fight|bubble)\b", low):
        place = m_go.group(1)
        if is_gaming:
            emit(98, f"{who} Wasn't Ready for Where This {topic_adj}Mission Went", "Curiosity hook")
            emit(94, f"Wait... This {topic_adj}Mission Took a Sudden Turn to the {place}", "Curiosity hook")
            emit(89, f"{who} Gets Caught Off Guard by This {topic_adj}Plot Twist", "Short highlight")
            emit(83, f"Nobody Expected This {topic_adj}Mission to End Up at the {place}", "Curiosity hook")
        else:
            emit(94, f"Wait... This Took a Sudden Turn to the {place}", "Curiosity hook")
            emit(89, f"{who} Gets Caught Off Guard by This Plot Twist", "Short highlight")

    # 9. Lost / confused ("what am i supposed to be doing")
    if re.search(r"\bwhat am i supposed to be doing\b|\bno idea what to do\b", low):
        if is_gaming:
            emit(94, f"When You Have Zero Clue What the Mission Wants{in_topic}", "Curiosity hook")
            emit(90, f"{who} Gets Completely Lost Mid-Mission{in_topic}", "Short highlight")
            emit(84, f"{who} Has No Idea What He's Supposed to Do Next{in_topic}", "Short highlight")
        else:
            emit(94, f"When You Have Zero Clue What to Do Next", "Curiosity hook")
            emit(88, f"{who} Has No Idea What He's Supposed to Do Next", "Short highlight")

    # 10. Escalating confrontation / fight cutscene
    heat_hits = sum(
        bool(re.search(p, low))
        for p in (
            r"\bmove out of my way\b",
            r"\btouch(?:ed)? me\b",
            r"\bshe'?s next\b",
            r"\bhere we go\b",
            r"\bfight\b",
            r"\bwho (?:the \w+ )?are you\b",
            r"\bwhat y'?all want\b",
        )
    )
    if heat_hits >= 2 or (heat_hits >= 1 and _profanity_count(full_text) >= 2):
        emit(97, f"This {topic_adj}Confrontation Went From 0 to 100 Fast", "Short highlight")
        emit(93, f"Things Escalate Fast in This {topic_adj}Showdown", "Short highlight")
        emit(88, f"Wait Until You See How This {topic_adj}Scene Escalates", "Curiosity hook")
        emit(83, f"{who} Reacts as This {topic_adj}Scene Gets Heated", "Short highlight")

    # 11. Universal viral Shorts patterns (works for ANY creator, game, vlog, or podcast!)
    # 11a. Fail / instant regret / disaster
    if re.search(r"\b(instant regret|messed up|blew up|exploded|ruined it|failed|just died|no way i died|lost everything)\b", low):
        emit(94, f"The Exact Moment Everything Went Wrong for {who}{in_topic}", "Curiosity hook")
        emit(89, f"Instant Regret for {who}{in_topic}", "Short highlight")
        emit(83, f"How Did {who} Mess This Up{in_topic}?!", "Curiosity hook")

    # 11b. Clutch / insane pull-off / disbelief
    if re.search(r"\b(clutched|no way that worked|actually worked|pulled it off|survived that|insane|unbelievable|beat it)\b", low):
        emit(94, f"No Way {who} Actually Pulled This Off{in_topic}", "Short highlight")
        emit(89, f"How Did {who} Survive This{in_topic}?!", "Curiosity hook")
        emit(83, f"Wait Until You See {who_poss} Craziest Highlight{in_topic}", "Curiosity hook")

    # 11c. Secret / twist / truth reveal
    if re.search(r"\b(plot twist|turns out|the truth is|nobody knows|secret)\b", low):
        emit(93, f"Wait Until You Hear the Twist{in_topic}", "Curiosity hook")
        emit(88, f"Nobody Saw This {topic_adj}Reveal Coming", "Curiosity hook")

    # 11d. "Why did we/I <action>?" -> curiosity question + highlight reframe
    m_why = re.search(r"\bwhy did (we|i) ([a-z0-9'\s]{4,55}?)(?:\?|$|[.!])", full_text, re.I)
    if m_why:
        subj = creator or ("We" if m_why.group(1).lower() == "we" else "He")
        act = _trim_clause(m_why.group(2), 8)
        if act:
            emit(92, f"Why Did {m_why.group(1).lower()} {act}?", "Curiosity hook")
            emit(87, f"The Real Reason {subj} Decided to {act}", "Curiosity hook")
            emit(81, f"What Actually Happened After They Tried to {act}", "Curiosity hook")

    # 11e. "I'm going to <action>" / "I need to <action>"
    m_act = re.search(r"\b(?:i'?m (?:just )?going to|i need to|we need to|we'?re going to) ([a-z0-9'\s]{4,48}?)(?:[.!?]|$)", full_text, re.I)
    if m_act:
        act = _trim_clause(_third_person_pronouns(m_act.group(1)), 7)
        if act and len(act.split()) >= 2:
            emit(85, f"Watch What Happens When {who} Tries to {act}", "Curiosity hook")
            emit(80, f"{who} Really Tried to {act}{in_topic}", "Short highlight")

    # 11f. "I can't believe <X>" / "no way <X>"
    m_bel = re.search(r"\b(?:can'?t believe|no way) ([a-z0-9'\s]{4,50}?)(?:[.!?]|$)", full_text, re.I)
    if m_bel:
        thing = _trim_clause(_third_person_pronouns(m_bel.group(1)), 7)
        if thing and len(thing.split()) >= 2:
            emit(88, f"This {topic_adj}Moment Left {who} Speechless", "Short highlight")
            emit(83, f"{who} Can't Believe {thing}{in_topic}", "Short highlight")

    # 11g. Keyword-grounded curiosity/highlight fallback (NEVER raw speech fragment or dry summary)
    words = [w.lower() for w in re.findall(r"[A-Za-z]{4,}", full_text) if w.lower() not in _TOPIC_STOP]
    counts = {}
    for w in words:
        counts[w] = counts.get(w, 0) + 1
    top_words = [w for w, _ in sorted(counts.items(), key=lambda kv: (-kv[1], words.index(kv[0])))][:3]
    if top_words:
        focus = " & ".join(w.capitalize() for w in top_words[:2])
        if creator and topic:
            emit(66, f"{creator} Didn't Expect This {focus} Moment in {topic}", "Curiosity hook")
            emit(62, f"The Wildest {focus} Highlight in {topic}", "Short highlight")
            emit(58, f"Wait Until You See {creator}'s Reaction in {topic}", "Curiosity hook")
        elif creator:
            emit(66, f"{creator} Didn't Expect This {focus} Moment", "Curiosity hook")
            emit(62, f"Wait Until You See {creator}'s Reaction to {focus}", "Curiosity hook")
        elif topic:
            emit(66, f"Nobody Expected This {focus} Moment in {topic}", "Curiosity hook")
            emit(62, f"The Best {focus} Highlight From {topic}", "Short highlight")

    # Sort by priority descending
    results.sort(key=lambda x: x[0], reverse=True)
    return results


def suggest_titles(clip, cues):
    campaign = (clip.get("studio_provenance") or {}).get("campaign") or {}
    ctx = extract_context(clip)
    context = ctx["context"]
    raw_yt = _strip_cta_and_tags((clip.get("metadata") or {}).get("youtube_title", ""), campaign)
    raw_desc = _strip_cta_and_tags((clip.get("metadata") or {}).get("description", ""), campaign)

    stitched = stitch_sentences(cues)
    full_text = _fix_spacing(" ".join(t for t, _ in stitched))

    proper = [x for x in (ctx["creator"], ctx["topic"], context) if x]
    pool = []
    seen = set()

    def add(text, origin, at=None, allow_short=False):
        text = _sentence_case(clean(text, 88), proper_nouns=proper)
        if not text:
            return False
        if not allow_short and is_incomplete_fragment(text):
            return False
        key = re.sub(r"\W+", "", text.casefold())
        if len(text) >= 10 and key and key not in seen:
            seen.add(key)
            pool.append({"id": uuid.uuid4().hex, "title": text, "basis": origin, "source_time": at})
            return True
        return False

    # 1. Primary: Descriptive & hook-driven editorial titles derived from what happens in the clip.
    if full_text:
        for _, title, basis, at in _describe_events(full_text, stitched, ctx):
            if len(pool) >= 5:
                break
            add(title, basis, at)

    # 2. Secondary (if fewer than 5): Clean complete question hooks (never raw fragments) + context framing.
    if len(pool) < 5 and stitched:
        for text, at in stitched:
            if len(pool) >= 5:
                break
            if "?" in text and _profanity_count(text) == 0:
                q = clean(text, 72)
                if not is_incomplete_fragment(q) and 4 <= len(q.split()) <= 12:
                    add(q, "Question hook", at)

    # 3. Metadata / context fallbacks (honest options for silent clips or minimal speech).
    base_raw = raw_yt or raw_desc
    base = clean(base_raw, 58)
    if not base or is_incomplete_fragment(base):
        base = f"{context} Highlight" if context else "Video Moment"

    if context and context.casefold() not in base.casefold():
        add(f"{base} | {context}", "Clip description + campaign", allow_short=True)
        add(f"{context}: {base}", "Campaign + clip description", allow_short=True)
        add(f"Highlight From {context}", "Campaign context", allow_short=True)

    for text, basis in (
        (base, "Clip description"),
        (f"Inside This Moment: {base}", "Clip description"),
        (f"{base} — Full Highlight", "Clip description"),
        (f"Don't Miss This: {base}", "Clip description"),
        (f"The Best Part: {base}", "Clip description"),
    ):
        if len(pool) >= 5:
            break
        add(text, basis, allow_short=True)

    return pool[:5]


def make_cover_headline(title, limit=56):
    """Build a crisp, complete cover headline from a full title (never cut mid-phrase or end on a dangling word)."""
    t = _fix_spacing(str(title or "").split("|")[0]).strip(" ,;:-")
    if len(t) <= limit:
        return t
    # Drop trailing game/platform location qualifiers first so the core hook stays 100% intact.
    short = re.sub(r"\s+(?:in GTA\s*(?:6|VI|5|V)|on Stream|in Real Life|Live on Stream)\s*$", "", t, flags=re.I).strip(" ,;:-")
    if 12 <= len(short) <= limit:
        return short
    # Trim cleanly by words, never leaving a dangling ending word or split "GTA" without "6".
    words = short.split()
    out = []
    for w in words:
        candidate = " ".join(out + [w])
        if len(candidate) > limit:
            break
        out.append(w)
    while len(out) > 3 and (out[-1].lower().strip(".,!?") in _DANGLING_END or out[-1].upper() == "GTA"):
        out.pop()
    return " ".join(out).strip(" ,;:-") or t[:limit].strip()


def short_video_hook(title, max_words=9, limit=50):
    """Build an ultra-punchy 3-7 word on-video seam hook without chopping off the payoff."""
    t = _fix_spacing(str(title or "").split("|")[0]).strip(" ,;:-")
    if not t:
        return ""
    # Strip trailing qualifiers like "in GTA 6" / "on Stream" / "for Chat" when shorter punch hits harder.
    punch = re.sub(r"\s+(?:in GTA\s*(?:6|VI|5|V)|on Stream|Live on Stream|in Real Life|for Chat)\s*([?!]*)$", r"\1", t, flags=re.I).strip(" ,;:-")
    # Compress wordy lead-ins into tight TikTok/Shorts hook banners while keeping the payoff intact.
    punch = re.sub(r"^Wait Until You (?:See|Hear)\s+", "", punch, flags=re.I)
    punch = re.sub(r"^The (?:Real Reason|Exact Moment|Moment)\s+", "", punch, flags=re.I)
    punch = re.sub(r"\bPhone Number\b", "Number", punch, flags=re.I)
    punch = re.sub(r"\bReally Told\b", "Told", punch, flags=re.I)
    if len(punch) <= limit and len(punch.split()) <= max_words + 1:
        return punch.upper()
    end_mark = "?!" if punch.endswith("?!") else ("?" if punch.endswith("?") else ("!" if punch.endswith("!") else ""))
    bare = punch.rstrip("?!.")
    words = bare.split()
    out = []
    for w in words:
        if len(out) >= max_words or (out and len(" ".join(out + [w])) > limit - len(end_mark)):
            break
        out.append(w)
    while len(out) > 2 and (out[-1].lower().strip(".,!?") in _DANGLING_END or out[-1].upper() == "GTA"):
        out.pop()
    return (" ".join(out).strip(" ,;:-") + end_mark).upper()


def cover_hook_variants(title, cues=None, clip=None):
    """Return auto-matched cover text lengths for each of the 5 viral thumbnail styles."""
    raw = _fix_spacing(str(title or "").split("|")[0]).strip(" ,;:-")
    raw = re.sub(r"(?<!\w)#[\w]+", "", raw).strip(" ,;:-")
    low = raw.lower()
    cue_blob = " ".join(str(c.get("text", "")) for c in (cues or [])).lower()
    combined = f"{low} {cue_blob}"

    extra_proper = ["GTA", "GTA 6", "KreekCraft", "Uber"]
    if isinstance(clip, dict):
        ctx = extract_context(clip)
        for val in (ctx.get("creator"), ctx.get("topic"), ctx.get("context")):
            if val:
                extra_proper.append(val)

    # 1. Red pill box (3-6 crisp words, natural headline/question style like 'Are GTA6 Crash Physics Broken?')
    pill = re.sub(r"\s+(?:in GTA\s*(?:6|VI|5|V)|on Stream|Live on Stream|for Chat)\s*([?!]*)$", r"\1", raw, flags=re.I).strip(" ,;:-")
    pill = re.sub(r"^When you have\s+", "", pill, flags=re.I)
    pill = re.sub(r"^Wait until you (?:see|hear)\s+", "", pill, flags=re.I)
    pill = re.sub(r"^The (?:real reason|exact moment|moment)\s+", "", pill, flags=re.I)
    pill_words = pill.split()
    if len(pill_words) > 6:
        end_m = "?!" if pill.endswith("?!") else ("?" if pill.endswith("?") else "")
        trimmed = pill.rstrip("?!.").split()[:6]
        while len(trimmed) > 3 and trimmed[-1].lower().strip(".,!?") in _DANGLING_END:
            trimmed.pop()
        pill = " ".join(trimmed) + end_m
    pill = _sentence_case(pill, proper_nouns=extra_proper)
    if not pill:
        pill = "Wait for this moment"

    # 2. Seam bold / blur header (2-4 punchy ALL-CAPS words like 'SPEED GETS PRESSED' or '*KAI'S ENDING*')
    seam_map = [
        (r"\bbanned\b", "ALMOST BANNED?!"),
        (r"\bleak.*(?:phone|number)\b", "LEAK HIS NUMBER?!"),
        (r"\buber\b", "CALLED AN UBER?!"),
        (r"\bcar crash\b", "WILD CRASH ADVICE"),
        (r"\bzero clue|completely lost|supposed to be doing\b", "COMPLETELY LOST?!"),
        (r"\bspoil|hid chat|refuses to show chat\b", "NO SPOILERS?!"),
        (r"\bsavings|next goal\b", "GOAL REACHED!"),
        (r"\bconfrontation|fight|escalate\b", "0 TO 100 FAST"),
        (r"\bsue\b", "YOU CAN SUE?!"),
        (r"\bclub\b", "PLOT TWIST?!"),
        (r"\bfree.*car|dream car\b", "DREAM CAR?!"),
    ]
    seam = ""
    for pat, label in seam_map:
        if re.search(pat, combined):
            seam = label
            break
    if not seam:
        sw = [w for w in re.sub(r"[^\w'\s?!]", "", pill).split()][:4]
        while len(sw) > 2 and sw[-1].lower().strip("?!.") in _DANGLING_END:
            sw.pop()
        seam = " ".join(sw).upper() or "WAIT FOR IT"

    # 3. Giant 1-2 word neon pop word (like 'WAIT CHAT' or 'BAD')
    pop_map = [
        (r"\bwait.*chat\b|\bchat\b.*\bwait\b", "WAIT CHAT"),
        (r"\bbanned\b", "BANNED?!"),
        (r"\bleak.*(?:phone|number)\b", "EXPOSED?!"),
        (r"\buber\b", "UBER?!"),
        (r"\bzero clue|completely lost|supposed to be doing\b", "LOST?!"),
        (r"\bcar crash\b", "UNHINGED"),
        (r"\bspoil|hid chat\b", "SPOILERS"),
        (r"\bconfrontation|fight|escalate\b", "CHAOS"),
        (r"\bsavings|next goal\b", "LOCKED IN"),
        (r"\bclub\b", "WAIT WHAT"),
        (r"\bsue\b", "SUED?!"),
        (r"\bdream car|free.*car\b", "FREE CAR?!"),
    ]
    pop = ""
    for pat, label in pop_map:
        if re.search(pat, combined):
            pop = label
            break
    if not pop:
        pw = [w for w in seam.split() if len(w.strip("?!")) >= 3][:2]
        pop = " ".join(pw).upper() or "NO WAY"

    return {"pill": pill, "seam": seam, "pop": pop}


def best_title(clip, cues):
    """Return the top recommended descriptive/hook title and compact cover text for a clip."""
    options = suggest_titles(clip, cues)
    title = options[0]["title"] if options else clean((clip.get("metadata") or {}).get("title", "Video Moment"), 80)
    cover = make_cover_headline(title, 56)
    return title, cover, options
