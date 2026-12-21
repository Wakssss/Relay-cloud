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
