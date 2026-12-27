"""Caption appearance presets, bundled CutVelo fonts, and honest word-reveal timing."""
from pathlib import Path
import re

DYNAMIC_STYLES = (
    'clean_reveal',
    'highlight_reveal',
    'bold_pop',
    'mint_focus',
    'comic_punch',
    'doom_editorial',
    'cinema_serif',
    'editorial_italic',
    'gothic_aura',
)
ACTIVE_HIGHLIGHT_STYLES = ('highlight_reveal', 'mint_focus', 'doom_editorial', 'gothic_aura')
MIXED_CASE_STYLES = ('editorial_italic', 'cinema')
ALL_STYLES = ('standard', 'cinema', *DYNAMIC_STYLES)
STYLE_CYCLE = (
    'highlight_reveal',
    'doom_editorial',
    'bold_pop',
    'cinema_serif',
    'mint_focus',
    'editorial_italic',
    'comic_punch',
    'gothic_aura',
    'clean_reveal',
    'cinema',
    'standard',
)

FONTS_DIR = Path(__file__).resolve().parent / 'fonts'

# Map every CutVelo caption style to its bundled font inside Relay-cloud/fonts/
STYLE_FONT_FILES = {
    'doom_editorial': 'Cinzel-Bold.ttf',
    'cinema_serif': 'Cinzel-Bold.ttf',
    'editorial_italic': 'FreeSerifBoldItalic.ttf',
    'gothic_aura': 'UnifrakturMaguntia.ttf',
    'bold_pop': 'DejaVuSans-Bold.ttf',
    'mint_focus': 'DejaVuSans-Bold.ttf',
    'comic_punch': 'DejaVuSans-Bold.ttf',
    'highlight_reveal': 'DejaVuSans-Bold.ttf',
    'clean_reveal': 'DejaVuSans-Bold.ttf',
    'cinema': 'FreeSerifBoldItalic.ttf',
    'standard': 'DejaVuSans-Bold.ttf',
}


def font_for_style(style: str) -> Path | None:
    """Return the bundled CutVelo TTF font for a caption style, with safe OS fallbacks."""
    fname = STYLE_FONT_FILES.get(str(style or '').strip().lower(), 'DejaVuSans-Bold.ttf')
    candidates = [
        FONTS_DIR / fname,
        FONTS_DIR / 'Cinzel-Bold.ttf',
        FONTS_DIR / 'DejaVuSans-Bold.ttf',
        Path('C:/Windows/Fonts/seguibl.ttf'),
        Path('C:/Windows/Fonts/ariblk.ttf'),
        Path('C:/Windows/Fonts/arialbd.ttf'),
        Path('/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf'),
        Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'),
        Path('/usr/share/fonts/truetype/freefont/FreeSansBold.ttf'),
    ]
    return next((p for p in candidates if p.is_file()), None)


def reserve_caption_style(store):
    """Shared persistent sequence for manual and Automatic exports, including restarts."""
    with store.connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS caption_style_cycle (id INTEGER PRIMARY KEY, next_index INTEGER NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT next_index FROM caption_style_cycle WHERE id=1').fetchone()
        index = row['next_index'] if row else 0
        db.execute('INSERT OR REPLACE INTO caption_style_cycle VALUES (1,?)', ((index + 1) % len(STYLE_CYCLE),))
    return STYLE_CYCLE[index % len(STYLE_CYCLE)]


def preset_appearance(style, text, width=1080, height=1920):
    """Return drawtext settings in output pixels, within a conservative safe width."""
    # (base_size, fontcolor, borderw, shadow_offset, y_ratio, active_color, box_enabled, box_alpha)
    presets = {
        'bold_pop': (64, 'white', 5, 3, .67, None, False, 0.55),
        'mint_focus': (52, 'white', 3, 2, .68, '0x83FFBF', False, 0.55),
        'comic_punch': (64, '0xFFE066', 5, 4, .62, None, False, 0.55),
        'cinema': (44, 'white', 1, 2, .78, None, True, 0.50),
        'doom_editorial': (58, '0xF6FBF8', 2, 4, .72, '0x50F0A4', True, 0.36),
        'cinema_serif': (56, '0xF4F8F6', 2, 4, .73, None, False, 0.40),
        'editorial_italic': (58, '0xF2F4F6', 1, 3, .74, None, True, 0.34),
        'gothic_aura': (64, '0xF4ECE8', 2, 4, .72, '0xF24C30', False, 0.40),
    }
    if style not in presets:
        return None
    size, color, border, shadow, y, active, box, box_alpha = presets[style]
    scale = width / 1080
    longest = max((len(line) for line in text.splitlines()), default=1)
    size = min(size, 900 / max(1, longest) / .68) * scale
    appearance = (
        f'fontsize={size}:fontcolor={color}:borderw={border * scale}:bordercolor=black@0.92:'
        f'shadowcolor=black@0.75:shadowx={shadow * scale}:shadowy={shadow * scale}:'
        f'box={int(box)}:boxcolor=black@{box_alpha:.2f}:boxborderw={int(round(18 * scale))}:'
        f'x=(w-text_w)/2:y={height * y}-(text_h/2)'
    )
    return {'size': size, 'filter': appearance, 'active_color': active, 'y': f'{height * y}-(text_h/2)'}


def reveal_cues(cues, start, end, preserve_case=False):
    words = []
    for cue in cues:
        if cue['end'] <= start or cue['start'] >= end:
            continue
        has_word_times = bool(cue.get('words'))
        for segment in cue.get('words') or [cue]:
            tokens = segment['text'].split()
            if not tokens:
                continue
            for i, text in enumerate(tokens):
                a = segment['start'] + (segment['end'] - segment['start']) * i / len(tokens)
                b = segment['start'] + (segment['end'] - segment['start']) * (i + 1) / len(tokens)
                if b <= start or a >= end:
                    continue
                # Require meaningful overlap at clip boundaries so grazed neighbour words never flash for 1 frame
                ov = min(end, b) - max(start, a)
                w_span = max(0.02, b - a)
                w_mid = 0.5 * (a + b)
                if has_word_times and not (ov >= 0.03 and (ov / w_span >= 0.35 or (start <= w_mid <= end))):
                    continue
                tok_out = text if preserve_case else text.upper()
                words.append({
                    'start': max(0.0, a - start),
                    'end': min(end, b) - start,
                    'text': tok_out,
                    'estimated': not has_word_times or len(tokens) > 1,
                })
    words.sort(key=lambda w: (w['start'], w['end']))
    # Ensure monotonic non-overlapping word starts inside the clipped window
    for idx in range(1, len(words)):
        if words[idx]['start'] < words[idx - 1]['end']:
            mid = 0.5 * (words[idx - 1]['end'] + words[idx]['start'])
            if mid > words[idx - 1]['start'] + 0.015 and words[idx]['end'] > mid + 0.015:
                words[idx - 1]['end'] = mid
                words[idx]['start'] = mid
            else:
                words[idx]['start'] = min(words[idx - 1]['end'], max(words[idx]['start'], words[idx]['end'] - 0.02))
    phrases = []
    phrase = []
    for word in words:
        if phrase and (len(phrase) >= 3 or len(' '.join(w['text'] for w in phrase) + ' ' + word['text']) > 18 or word['start'] - phrase[-1]['end'] > .45):
            phrases.append(phrase)
            phrase = []
        phrase.append(word)
        if re.search(r'[.!?]["\'\u201d\u2019)]*$', word['text']):
            phrases.append(phrase)
            phrase = []
    if phrase:
        phrases.append(phrase)
    events = []
    for k, phrase in enumerate(phrases):
        next_phrase = phrases[k + 1][0]['start'] if k + 1 < len(phrases) else end - start
        for i, word in enumerate(phrase):
            finish = phrase[i + 1]['start'] if i + 1 < len(phrase) else min(next_phrase, word['end'] + .25, end - start)
            if finish > word['start']:
                events.append({
                    'start': round(word['start'], 3),
                    'end': round(finish, 3),
                    'text': ' '.join(w['text'] for w in phrase[:i + 1]),
                    'active_text': word['text'],
                    'prefix': ' '.join(w['text'] for w in phrase[:i]) + (' ' if i else ''),
                    'estimated': any(w['estimated'] for w in phrase),
                })
    return events


_KEYWORD_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "so", "because", "as",
    "of", "in", "on", "at", "to", "for", "from", "by", "with", "about", "into", "over",
    "is", "am", "are", "was", "were", "be", "been", "being", "have", "has", "had", "do",
    "does", "did", "will", "would", "could", "should", "can", "may", "might", "must",
    "i", "me", "my", "we", "us", "our", "you", "your", "he", "him", "his", "she", "her",
    "it", "its", "they", "them", "their", "this", "that", "these", "those", "there", "here",
    "just", "really", "very", "like", "um", "uh", "uhh", "umm", "yeah", "yep", "nah",
    "okay", "ok", "well", "actually", "literally", "basically", "honestly", "mean", "know",
    "think", "going", "gonna", "wanna", "gotta", "kind", "sort", "thing", "things", "stuff",
    "get", "got", "make", "made", "come", "came", "take", "took", "say", "said", "says",
    "one", "some", "any", "all", "even", "also", "still", "when", "what", "which", "who",
    "how", "why", "where", "than", "then", "now", "right", "way", "out", "up", "down",
})


def keyword_cues(cues, start, end, preserve_case=False, min_gap=1.35, max_pops=8):
    """Extract only sparse, punchy 1-3 word keyword captions (no filler/empty words) spaced cleanly across the clip."""
    clip_len = max(0.2, float(end) - float(start))
    raw_words = []
    for cue in cues or []:
        if cue['end'] <= start or cue['start'] >= end:
            continue
        has_word_times = bool(cue.get('words'))
        for seg in cue.get('words') or [cue]:
            toks = str(seg.get('text') or seg.get('word') or '').split()
            if not toks:
                continue
            for i, tok in enumerate(toks):
                a = seg['start'] + (seg['end'] - seg['start']) * i / len(toks)
                b = seg['start'] + (seg['end'] - seg['start']) * (i + 1) / len(toks)
                if b <= start or a >= end:
                    continue
                ov = min(end, b) - max(start, a)
                w_span = max(0.02, b - a)
                w_mid = 0.5 * (a + b)
                if has_word_times and not (ov >= 0.03 and (ov / w_span >= 0.35 or (start <= w_mid <= end))):
                    continue
                raw_words.append({
                    'start': max(0.0, a - start),
                    'end': min(clip_len, b - start),
                    'text': tok,
                    'core': re.sub(r"[^\w%$+\-']+", "", tok).casefold(),
                })

    if not raw_words:
        return []
    raw_words.sort(key=lambda w: (w['start'], w['end']))

    def _word_impact(w):
        core = w['core']
        raw = w['text']
        if not core or len(core) <= 1:
            return 0.0
        if core in _KEYWORD_STOPWORDS:
            return 0.0
        score = 1.0
        if re.search(r"\d", core) or "%" in raw or "$" in raw:
            score += 3.2  # Numbers/stats ("10X", "100%", "$50K") always pop
        if len(core) >= 6:
            score += 1.0
        if raw.endswith(("!", "?")):
            score += 1.4
        if raw[:1].isupper() and len(core) >= 3:
            score += 0.6
        return score

    # Build short 1-2 word impactful candidates around peak words
    candidates = []
    n = len(raw_words)
    for i, w in enumerate(raw_words):
        sc = _word_impact(w)
        if sc <= 0.0:
            continue
        grp = [w]
        total_sc = sc
        # Pair with immediately following high-impact word (e.g. "10X RISK", "COLD PLUNGE", "NEVER STOP")
        if i + 1 < n and (raw_words[i + 1]['start'] - w['end']) <= 0.28:
            sc_next = _word_impact(raw_words[i + 1])
            if sc_next >= 1.0 and len(w['text']) + len(raw_words[i + 1]['text']) <= 16:
                grp.append(raw_words[i + 1])
                total_sc += sc_next * 0.85
        txt = " ".join(x['text'].strip(".,;:") for x in grp).strip()
        if not txt:
            continue
        if not preserve_case:
            txt = txt.upper()
        st = round(grp[0]['start'], 3)
        en = round(min(clip_len, max(grp[-1]['end'] + 0.30, st + 0.75), st + 1.25), 3)
        if en > st + 0.15:
            candidates.append({
                'start': st,
                'end': en,
                'text': txt,
                'active_text': grp[-1]['text'].strip(".,;:").upper() if not preserve_case else grp[-1]['text'].strip(".,;:"),
                'prefix': (grp[0]['text'].strip(".,;:").upper() + " ") if (len(grp) > 1 and not preserve_case) else ((grp[0]['text'].strip(".,;:") + " ") if len(grp) > 1 else ""),
                'score': total_sc,
                'estimated': False,
            })

    # Greedily select top non-overlapping keyword pops spaced by min_gap
    cap_pops = max(3, min(max_pops, int(round(clip_len / 2.6))))
    candidates.sort(key=lambda c: (-c['score'], c['start']))
    chosen = []
    for cand in candidates:
        if any(not (cand['end'] + min_gap <= ex['start'] or cand['start'] >= ex['end'] + min_gap) for ex in chosen):
            continue
        chosen.append({k: v for k, v in cand.items() if k != 'score'})
        if len(chosen) >= cap_pops:
            break
    chosen.sort(key=lambda c: c['start'])
    if not chosen and raw_words:
        # Short clip containing only common words: keep 1-2 longest words so enabled captions never go totally blank
        fb = max(raw_words, key=lambda w: (len(w['core']), -w['start']))
        txt = fb['text'].strip(".,;:")
        if txt:
            if not preserve_case:
                txt = txt.upper()
            st = round(fb['start'], 3)
            en = round(min(clip_len, max(fb['end'] + 0.30, st + 0.75), st + 1.25), 3)
            if en > st + 0.15:
                chosen.append({
                    'start': st,
                    'end': en,
                    'text': txt,
                    'active_text': txt,
                    'prefix': '',
                    'estimated': False,
                })
    return chosen


def _tag_palette(style: str) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Return (glow_rgba, fg_rgba, stroke_rgba) matching the edit's caption style."""
    st = str(style or '').strip().lower()
    if st == 'doom_editorial':
        return (68, 235, 152, 225), (232, 253, 242, 245), (10, 32, 20, 215)
    if st == 'gothic_aura':
        return (242, 76, 48, 225), (252, 238, 234, 245), (28, 8, 8, 220)
    if st in ('comic_punch', 'highlight_reveal'):
        return (255, 220, 75, 220), (255, 248, 215, 245), (26, 20, 6, 220)
    # Default Goku MUI silver-cyan serif glow
    return (60, 205, 255, 225), (228, 248, 255, 245), (12, 34, 54, 215)


def render_channel_watermark_png(
    tag_text: str,
    out_path: Path,
    width: int = 1080,
    height: int = 1920,
    caption_style: str = 'cinema_serif',
    y_ratio: float = 0.855,
) -> dict | None:
    """Render subtle glowing serif in-video channel watermark (modeled on the Dragon Ball Goku edit)."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    clean = re.sub(r'[^\x20-\x7E]', '', str(tag_text or '')).strip()[:32]
    if not clean:
        return None
    font_path = FONTS_DIR / 'Cinzel-Bold.ttf'
    if not font_path.is_file():
        font_path = font_for_style(caption_style)
    if not font_path:
        return None

    scale = width / 1080.0
    label = clean.upper()
    font = ImageFont.truetype(str(font_path), max(16, int(round(32 * scale))))
    dummy = ImageDraw.Draw(Image.new('RGBA', (10, 10)))
    max_w = int(width * 0.65)
    while font.size > 14 and dummy.textlength(label, font=font) > max_w:
        font = ImageFont.truetype(str(font_path), max(14, int(font.size * 0.88)))

    tw = int(dummy.textlength(label, font=font))
    x = (width - tw) // 2
    y = int(round(height * max(0.50, min(0.92, y_ratio)))) - font.size // 2

    glow_col, fg_col, stroke_col = _tag_palette(caption_style)
    glow = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    txt = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(glow).text(
        (x, y), label, font=font,
        fill=(glow_col[0], glow_col[1], glow_col[2], 190),
        stroke_width=max(2, int(round(4 * scale))),
        stroke_fill=(glow_col[0], glow_col[1], glow_col[2], 190),
    )
    ImageDraw.Draw(txt).text(
        (x, y), label, font=font,
        fill=(fg_col[0], fg_col[1], fg_col[2], 215),
        stroke_width=max(1, int(round(1.5 * scale))),
        stroke_fill=stroke_col,
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=max(4, int(round(8 * scale)))))
    comp = Image.alpha_composite(glow, txt)
    comp.save(str(out_path), 'PNG')
    return {'path': str(out_path), 'text': label}


def render_channel_endcard_png(
    tag_text: str,
    out_path: Path,
    width: int = 1080,
    height: int = 1920,
    caption_style: str = 'cinema_serif',
) -> dict | None:
    """Render spaced-out glowing center end-card channel tag (modeled on the Goku 'C U T V E L O' outro)."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    clean = re.sub(r'[^\x20-\x7E]', '', str(tag_text or '')).strip()[:28]
    if not clean:
        return None
    font_path = FONTS_DIR / 'Cinzel-Bold.ttf'
    if not font_path.is_file():
        font_path = font_for_style(caption_style)
    if not font_path:
        return None

    scale = width / 1080.0
    # Spaced-out editorial tracking ('CUTVELO' -> 'C U T V E L O') when short enough
    raw_up = clean.upper()
    spaced = ' '.join(list(raw_up)) if len(raw_up) <= 14 and '  ' not in raw_up else raw_up
    font = ImageFont.truetype(str(font_path), max(26, int(round(72 * scale))))
    dummy = ImageDraw.Draw(Image.new('RGBA', (10, 10)))
    max_w = int(width * 0.86)
    for _ in range(8):
        if dummy.textlength(spaced, font=font) <= max_w:
            break
        font = ImageFont.truetype(str(font_path), max(20, int(font.size * 0.86)))

    bb = dummy.textbbox((0, 0), spaced, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    x = (width - tw) // 2 - bb[0]
    y = (height - th) // 2 - bb[1]

    glow_col, fg_col, stroke_col = _tag_palette(caption_style)
    canvas = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    # Soft radial dark backdrop so glowing end-card pops cleanly on bright or dark frames
    scrim = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    px, py = tw // 2 + int(round(110 * scale)), th // 2 + int(round(70 * scale))
    ImageDraw.Draw(scrim).ellipse(
        [width // 2 - px, height // 2 - py, width // 2 + px, height // 2 + py],
        fill=(6, 10, 18, 165),
    )
    canvas = Image.alpha_composite(canvas, scrim.filter(ImageFilter.GaussianBlur(radius=max(14, int(round(42 * scale))))))

    glow = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    txt = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(glow).text(
        (x, y), spaced, font=font,
        fill=glow_col,
        stroke_width=max(3, int(round(8 * scale))),
        stroke_fill=glow_col,
    )
    ImageDraw.Draw(txt).text(
        (x, y), spaced, font=font,
        fill=fg_col,
        stroke_width=max(1, int(round(2 * scale))),
        stroke_fill=stroke_col,
    )
    canvas = Image.alpha_composite(canvas, glow.filter(ImageFilter.GaussianBlur(radius=max(8, int(round(18 * scale))))))
    canvas = Image.alpha_composite(canvas, glow.filter(ImageFilter.GaussianBlur(radius=max(3, int(round(6 * scale))))))
    canvas = Image.alpha_composite(canvas, txt)
    canvas.save(str(out_path), 'PNG')
    return {'path': str(out_path), 'text': spaced}


_STYLE_FONT_FAMILIES = {
    'doom_editorial': ('Cinzel', True, False),
    'cinema_serif': ('Cinzel', True, False),
    'editorial_italic': ('FreeSerif', True, True),
    'gothic_aura': ('UnifrakturMaguntia', False, False),
    'cinema': ('FreeSerif', True, True),
}


def _ass_color(spec: str, alpha: int = 0) -> str:
    """Convert 'white' / 'yellow' / '0xRRGGBB' / '#RRGGBB' into ASS &HAABBGGRR."""
    s = str(spec or 'white').strip().lower()
    named = {'white': 'FFFFFF', 'yellow': 'FFE600', 'black': '000000'}
    hx = named.get(s)
    if not hx:
        hx = s.replace('0x', '').replace('#', '')
        if len(hx) != 6 or not all(c in '0123456789abcdef' for c in hx):
            hx = 'FFFFFF'
    r, g, b = hx[0:2].upper(), hx[2:4].upper(), hx[4:6].upper()
    return f"&H{max(0, min(255, int(alpha))):02X}{b}{g}{r}"


def _ass_time(sec: float) -> str:
    cs = max(0, int(round(float(sec) * 100)))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def _ass_escape(text: str) -> str:
    return (
        str(text or '')
        .replace('\\', r'\\')
        .replace('{', r'\{')
        .replace('}', r'\}')
        .replace('\n', r'\N')
    )


def build_ass_captions(
    visual_cues: list[dict],
    style: str,
    width: int,
    height: int,
    moment: dict | None = None,
    use_split_screen: bool = False,
    y_ratio_override: float | None = None,
) -> str:
    """Generate a single ASS subtitle script matching CutVelo's caption styles (1 libass filter vs 100+ drawtext)."""
    st = str(style or 'clean_reveal').strip().lower()
    moment = moment or {}
    scale = width / 1080.0
    font_name, bold, italic = _STYLE_FONT_FAMILIES.get(st, ('DejaVu Sans', True, False))

    # (base_size, base_color, border, shadow, y_ratio, active_color, box_enabled, box_alpha)
    presets = {
        'bold_pop': (64, 'white', 5, 3, 0.67, None, False, 0.55),
        'mint_focus': (52, 'white', 3, 2, 0.68, '0x83FFBF', False, 0.55),
        'comic_punch': (64, '0xFFE066', 5, 4, 0.62, None, False, 0.55),
        'cinema': (44, 'white', 1, 2, 0.78, None, True, 0.50),
        'doom_editorial': (58, '0xF6FBF8', 2, 4, 0.72, '0x50F0A4', True, 0.36),
        'cinema_serif': (56, '0xF4F8F6', 2, 4, 0.73, None, False, 0.40),
        'editorial_italic': (58, '0xF2F4F6', 1, 3, 0.74, None, True, 0.34),
        'gothic_aura': (64, '0xF4ECE8', 2, 4, 0.72, '0xF24C30', False, 0.40),
    }

    if st in presets:
        base_size, base_col, border, shadow, y_ratio, active_col, box_on, box_alpha = presets[st]
    elif st in DYNAMIC_STYLES:
        base_size = 62
        base_col = 'white'
        border = 5
        shadow = 3
        y_ratio = 0.72 if use_split_screen else 0.68
        active_col = '0xFFE600' if st in ACTIVE_HIGHLIGHT_STYLES else None
        box_on, box_alpha = False, 0.45
    else:
        base_size = float(moment.get('caption_size', 48))
        base_col = str(moment.get('caption_color', 'white'))
        border = 3
        shadow = 2
        y_ratio = float(moment.get('caption_y', 72 if use_split_screen else 58.33)) / 100.0
        active_col = None
        box_on, box_alpha = True, 0.45

    if y_ratio_override is not None:
        y_ratio = max(0.18, min(0.88, float(y_ratio_override)))

    primary = _ass_color(base_col, 0)
    outline_col = _ass_color('black', 20)
    back_alpha = int(round((1.0 - box_alpha) * 255)) if box_on else 120
    back_col = _ass_color('black', back_alpha)
    border_style = 3 if box_on else 1
    out_px = max(1.0, round(border * scale, 1))
    sh_px = max(1.0, round(shadow * scale, 1))
    default_fs = max(18, int(round(base_size * scale)))

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "ScaledBorderAndShadow: yes",
        "WrapStyle: 2",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        (
            f"Style: Default,{font_name},{default_fs},{primary},{primary},{outline_col},{back_col},"
            f"{-1 if bold else 0},{-1 if italic else 0},0,0,100,100,0,0,{border_style},{out_px},{sh_px},5,36,36,24,1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    cx = width // 2
    cy = int(round(height * y_ratio))
    active_ass = _ass_color(active_col, 0) if (active_col and st in ACTIVE_HIGHLIGHT_STYLES) else None

    for cue in visual_cues:
        start_s = float(cue.get('start', 0.0))
        end_s = float(cue.get('end', start_s + 0.1))
        if end_s <= start_s:
            continue
        raw_text = str(cue.get('text') or '')
        longest = max((len(ln) for ln in raw_text.splitlines()), default=1)
        if st in presets:
            fs = min(base_size, 900.0 / max(1, longest) / 0.68) * scale
        elif st in DYNAMIC_STYLES:
            fs = min(62.0, 900.0 / max(1, longest) / 0.64) * scale
        else:
            fs = base_size * scale
        fs_int = max(16, int(round(fs)))
        override = f"{{\\an5\\pos({cx},{cy})\\fs{fs_int}}}"

        if active_ass and cue.get('active_text'):
            prefix = _ass_escape(cue.get('prefix') or '')
            active = _ass_escape(cue.get('active_text') or '')
            body = f"{override}{prefix}{{\\1c{active_ass}}}{active}{{\\1c{primary}}}"
        else:
            body = f"{override}{_ass_escape(raw_text)}"
        lines.append(f"Dialogue: 0,{_ass_time(start_s)},{_ass_time(end_s)},Default,,0,0,0,,{body}")

    return "\n".join(lines) + "\n"

