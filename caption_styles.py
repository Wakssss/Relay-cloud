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
        for segment in cue.get('words') or [cue]:
            tokens = segment['text'].split()
            for i, text in enumerate(tokens):
                a = segment['start'] + (segment['end'] - segment['start']) * i / len(tokens)
                b = segment['start'] + (segment['end'] - segment['start']) * (i + 1) / len(tokens)
                if b <= start or a >= end:
                    continue
                # Avoid displaying an entire partially clipped phrase at the cut.
                tok_out = text if preserve_case else text.upper()
                words.append({
                    'start': max(0, a - start),
                    'end': min(end, b) - start,
                    'text': tok_out,
                    'estimated': not cue.get('words') or len(tokens) > 1,
                })
    words.sort(key=lambda w: w['start'])
    phrases = []
    phrase = []
    for word in words:
        if phrase and (len(phrase) >= 3 or len(' '.join(w['text'] for w in phrase) + ' ' + word['text']) > 18 or word['start'] - phrase[-1]['end'] > .45):
            phrases.append(phrase)
            phrase = []
        phrase.append(word)
        if re.search(r'[.!?]["\u201d\u2019]*$', word['text']):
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
                    'start': word['start'],
                    'end': finish,
                    'text': ' '.join(w['text'] for w in phrase[:i + 1]),
                    'active_text': word['text'],
                    'prefix': ' '.join(w['text'] for w in phrase[:i]) + (' ' if i else ''),
                    'estimated': any(w['estimated'] for w in phrase),
                })
    return events
