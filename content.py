"""Free, deterministic metadata and footage-based covers. No AI service calls."""

import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat, ImageFilter, ImageEnhance

TOPICS = {
    "gaming": ["gaming", "gamingclips", "gamer"],
    "football": ["football", "footballclips", "soccer"],
    "fitness": ["fitness", "workout", "training"],
    "food": ["food", "cooking", "foodvideo"],
    "travel": ["travel", "travelvideo", "explore"],
    "comedy": ["comedy", "funny", "funnyvideos"],
    "music": ["music", "livemusic", "musicvideo"],
    "lifestyle": ["lifestyle", "dailyvlog"],
}
STOP = set(
    "the a an this that with from into and or to of for in on at is it my our your his her their he she they i we you was were has have had video clip watch really very just wait what when where who why how know mean going need want yeah okay like chat them then here there some more much back down over only even still make take give think come look said says told good right never always every about because actually literally dont cant wont didnt doesnt isnt arent youre thats whats hate love thing things stuff gonna wanna gotta will would could should been being doing done well else bitch fuck fucking shit motherfuck asshole damn".split()
)


INSTAGRAM_MAX_HASHTAGS = 3


def lowercase_hashtags(text):
    """Normalize every #Hashtag in text to strictly lowercase (#hashtag)."""
    return re.sub(r"(?<!\w)#[\w]+", lambda m: m.group(0).lower(), str(text or ""))


def limit_hashtags(text, max_tags=INSTAGRAM_MAX_HASHTAGS):
    """Lowercase hashtags, deduplicate them, and keep at most max_tags #hashtags in text."""
    seen = set()
    kept = 0

    def _repl(match):
        nonlocal kept
        tag = match.group(0).lower()
        if tag in seen or kept >= max_tags:
            return ""
        seen.add(tag)
        kept += 1
        return tag

    cleaned = re.sub(r"(?<!\w)#(?=\w*[A-Za-z])\w+", _repl, str(text or ""))
    # Tidy extra spaces on each line without collapsing intentional blank lines
    lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in cleaned.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def sanitize_instagram_caption(text, max_tags=INSTAGRAM_MAX_HASHTAGS):
    """Strip off-platform 'on YouTube'/'on TikTok' promos that Instagram downranks, and cap at max_tags lowercase hashtags."""
    cleaned = str(text or "")
    cleaned = re.sub(
        r"\b(?:subscribe(?:\s+now)?(?:\s+on)?|check out our|follow us on)\s+(?:youtube(?:\s+shorts)?|yt|tiktok)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(?:on|via|over on|from)\s+(?:youtube(?:\s+shorts)?|yt|tiktok)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+([,!?.])", r"\1", cleaned)
    return limit_hashtags(cleaned, max_tags=max_tags)


def hashtags(text):
    result = []
    seen = set()
    for word in re.findall(r"[^\W_]+", str(text or ""), re.UNICODE):
        low = word.lower()
        if low not in seen:
            seen.add(low)
            result.append(low)
    return result


_TOPIC_TO_CATEGORY = {
    "gaming": ("20", "Gaming", ["gaming", "gamingclips"]),
    "football": ("17", "Sports", ["sports", "football"]),
    "fitness": ("17", "Sports", ["sports", "fitness"]),
    "food": ("26", "Howto & Style", ["food", "cooking"]),
    "travel": ("19", "Travel & Events", ["travel", "explore"]),
    "comedy": ("23", "Comedy", ["comedy", "funny"]),
    "music": ("10", "Music", ["music", "musicclips"]),
    "lifestyle": ("22", "People & Blogs", ["lifestyle", "vlog"]),
}

_CATEGORY_RULES = (
    (
        "20",
        "Gaming",
        ["gaming", "gamingclips"],
        re.compile(
            r"\b(?:gta\s*(?:6|vi|5|v|4|iv)?|gta6|gta5|gtavi|gtav|grand[\s_-]*theft[\s_-]*auto|kreekcraft|"
            r"roblox|minecraft|fortnite|valorant|call[\s_-]*of[\s_-]*duty|warzone|apex[\s_-]*legends|"
            r"elden[\s_-]*ring|cs2|csgo|fifa|ea[\s_-]*fc|nba[\s_-]*2k|overwatch|marvel[\s_-]*rivals|"
            r"pubg|rocket[\s_-]*league|helldivers|palworld|cyberpunk|red[\s_-]*dead|rdr2|zelda|mario|"
            r"pokemon|rust|tarkov|rainbow[\s_-]*six|brawl[\s_-]*stars|among[\s_-]*us|lethal[\s_-]*company|"
            r"schedule[\s_-]*1|blox[\s_-]*fruits|gaming|gamer|gameplay|playthrough|speedrun|esports|"
            r"ps5|playstation|xbox|nintendo|boss[\s_-]*fight|final[\s_-]*mission)\b",
            re.I,
        ),
    ),
    (
        "17",
        "Sports",
        ["sports", "sportsclips"],
        re.compile(
            r"\b(?:football|soccer|nba|nfl|ufc|mma|boxing|f1|formula[\s_-]*1|wwe|cricket|rugby|tennis|"
            r"golf|sports|goalkeeper|penalty|touchdown|dunk|knockout|workout|fitness|gym)\b",
            re.I,
        ),
    ),
    (
        "23",
        "Comedy",
        ["comedy", "funny"],
        re.compile(r"\b(?:comedy|funny|prank|meme|skit|stand[\s_-]*up|parody|hilarious)\b", re.I),
    ),
    (
        "10",
        "Music",
        ["music", "musicclips"],
        re.compile(r"\b(?:livemusic|musicvideo|music[\s_-]*video|new[\s_-]*song|concert|hiphop|rapper|remix|guitar|piano|singer)\b", re.I),
    ),
    (
        "28",
        "Science & Technology",
        ["tech", "technology"],
        re.compile(r"\b(?:tech|technology|iphone|android|coding|programming|software|robot|science|physics|space|gpu|gadget|unboxing)\b", re.I),
    ),
    (
        "26",
        "Howto & Style",
        ["howto", "tips"],
        re.compile(r"\b(?:tutorial|how[\s_-]*to|diy|recipe|cooking|makeup|skincare|fashion|outfit|grwm)\b", re.I),
    ),
    (
        "2",
        "Autos & Vehicles",
        ["cars", "automotive"],
        re.compile(r"\b(?:supercar|motorcycle|drift|exhaust|automotive|ferrari|lamborghini|porsche|bmw|tesla)\b", re.I),
    ),
    (
        "19",
        "Travel & Events",
        ["travel", "explore"],
        re.compile(r"\b(?:travel|vacation|hotel|flight|airport|roadtrip|explore)\b", re.I),
    ),
    (
        "24",
        "Entertainment",
        ["entertainment", "clips"],
        re.compile(r"\b(?:podcast|interview|drama|celebrity|movie|film|tv[\s_-]*show|anime|netflix|trailer|entertainment|ishowspeed|kai[\s_-]*cenat|mrbeast)\b", re.I),
    ),
    (
        "27",
        "Education",
        ["education", "learning"],
        re.compile(r"\b(?:education|history|explained|lesson|finance|investing|business|psychology|study)\b", re.I),
    ),
    (
        "25",
        "News & Politics",
        ["news", "trending"],
        re.compile(r"\b(?:breaking[\s_-]*news|politics|election|debate|world[\s_-]*news)\b", re.I),
    ),
)


def detect_category_info(text="", topic="", clip=None):
    """Detect the matching YouTube category ID, name, and lowercase category tags for a Short."""
    t_key = str(topic or "").strip().lower()
    if t_key in _TOPIC_TO_CATEGORY:
        cid, name, ctags = _TOPIC_TO_CATEGORY[t_key]
        return {"id": cid, "name": name, "tags": list(ctags)}

    parts = [str(text or "")]
    if isinstance(clip, dict):
        m = clip.get("metadata") or {}
        prov = clip.get("studio_provenance") or {}
        camp = prov.get("campaign") or {}
        parts.extend([
            str(m.get("youtube_title", "")),
            str(m.get("description", "")),
            " ".join(str(t) for t in m.get("youtube_hashtags", m.get("hashtags", []))),
            str(camp.get("title", "")),
            str(camp.get("description", "")),
            " ".join(str(x) for x in (camp.get("topics") or [])),
            str(clip.get("filename", "")),
        ])
    blob = re.sub(r"[_\-/\\]+", " ", " ".join(p for p in parts if p)).lower()
    for cid, name, ctags, pattern in _CATEGORY_RULES:
        if pattern.search(blob):
            return {"id": cid, "name": name, "tags": list(ctags)}
    return {"id": "22", "name": "People & Blogs", "tags": ["vlog", "lifestyle"]}


def metadata(description, topic="", supplied_tags="", supplied_title=""):
    description = " ".join(description.split()).strip()
    if not description:
        raise ValueError("Add a short description of what happens in the video.")
    title = supplied_title.strip() or re.split(r"(?<=[.!?])\s", description)[0]
    title = lowercase_hashtags(title.strip().rstrip(".")[:95])
    description_clean = lowercase_hashtags(description)
    cat = detect_category_info(f"{title} {description_clean} {supplied_tags}", topic=topic)
    words = [
        w.lower()
        for w in re.findall(r"[^\W_]+", description_clean)
        if len(w) > 3 and w.lower() not in STOP
    ]
    if supplied_tags.strip():
        tags = hashtags(supplied_tags)
    else:
        base_topic_tags = TOPICS.get(topic, []) or cat["tags"]
        tags = hashtags(" ".join(list(base_topic_tags) + words[:3]))[:5]
    suffix = " ".join("#" + t for t in tags)
    title_clean = re.sub(r"(?<!\w)#[\w]+", "", title).strip() or title
    caption = (title_clean[:1800] + (" " + suffix if suffix else "")).strip()
    topical = [t.lower() for t in tags if t.casefold() not in
               ("shorts", "viral", "reelsinstagram", "explorepage")]
    youtube_tags = hashtags(" ".join(["shorts", "viral", *topical]))
    instagram_tags = hashtags(" ".join([*topical[:2], "reelsinstagram", "explorepage"]))[:INSTAGRAM_MAX_HASHTAGS]
    yt_desc = " ".join("#" + t.lower() for t in youtube_tags)
    ig_caption = sanitize_instagram_caption(
        (title_clean[:1800] + (" " + " ".join("#" + t.lower() for t in instagram_tags) if instagram_tags else "")).strip(),
        INSTAGRAM_MAX_HASHTAGS,
    )
    return {
        "title": title,
        "description": description_clean,
        "hashtags": tags,
        "youtube_hashtags": youtube_tags,
        "instagram_hashtags": instagram_tags,
        "youtube_category_id": cat["id"],
        "youtube_category_name": cat["name"],
        "youtube_title": title,
        "youtube_description": yt_desc,
        "instagram_title": ig_caption,
        "tiktok_title": caption,
        "cover_text": " ".join(title.split()[:7])[:65],
    }


def _display_dimensions(stream):
    """Return display (width, height), accounting for iPhone/mobile 90/270-degree rotation metadata."""
    w = int(stream.get("width") or 0)
    h = int(stream.get("height") or 0)
    rot = 0
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            rot = int(round(float(tags["rotate"])))
        except (TypeError, ValueError):
            rot = 0
    if not rot:
        for sd in stream.get("side_data_list") or []:
            if isinstance(sd, dict) and "rotation" in sd:
                try:
                    rot = int(round(float(sd["rotation"])))
                    break
                except (TypeError, ValueError):
                    pass
    if abs(rot) % 180 == 90:
        return h, w
    return w, h


def probe(path):
    if not shutil.which("ffprobe"):
        raise ValueError("FFprobe is missing. Install FFmpeg and add it to PATH.")
    p = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        timeout=45,
    )
    if p.returncode:
        raise ValueError("This file could not be read as a video.")
    info = json.loads(p.stdout)
    stream = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    if stream is None:
        raise ValueError("The file has no video stream.")
    duration = float(info.get("format", {}).get("duration", 0))
    if not 3 <= duration <= 180:
        raise ValueError(
            "For posting to all three, use a video between 3 seconds and 3 minutes."
        )
    disp_w, disp_h = _display_dimensions(stream)
    if disp_w > disp_h:
        raise ValueError(
            "Use a portrait or square video for Shorts and Reels. Export a vertical version first."
        )
    if stream.get("codec_name") != "h264":
        raise ValueError(
            "Export your video as H.264 in an MP4 file first. This app preserves the original video."
        )
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    if audio and any(s.get("codec_name") != "aac" for s in audio):
        raise ValueError(
            "Export with AAC audio for compatibility across all three platforms."
        )
    return {
        "duration": round(duration, 2),
        "width": disp_w,
        "height": disp_h,
        "codec": stream["codec_name"],
    }


def ensure_compatible(path, output_path=None):
    """Auto-transcode non-H.264 video, non-AAC audio, or .mov/.m4v container into a compatible H.264+AAC MP4."""
    if not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
        return False
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        capture_output=True,
        timeout=45,
    )
    if p.returncode:
        return False
    info = json.loads(p.stdout)
    stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if stream is None:
        return False
    duration = float(info.get("format", {}).get("duration", 0))
    disp_w, disp_h = _display_dimensions(stream)
    if not (3 <= duration <= 180) or disp_w > disp_h:
        return False
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    video_ok = stream.get("codec_name") == "h264"
    audio_ok = not audio or all(s.get("codec_name") == "aac" for s in audio)
    src = Path(path)
    dest = Path(output_path) if output_path else src
    container_ok = src.suffix.lower() == ".mp4" and dest == src
    if video_ok and audio_ok and container_ok:
        return False
    tmp = dest.with_suffix(".compat.mp4")
    cloud = os.name != "nt" and bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))
    in_threads = ["-threads", "1"] if cloud else []
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *in_threads, "-i", str(src)]
    if video_ok:
        cmd += ["-c:v", "copy"]
    else:
        if os.name == "nt":
            v_enc = ["-c:v", "h264_mf", "-b:v", "24M"]
        elif cloud:
            v_enc = [
                "-c:v", "libx264", "-preset", "superfast", "-crf", "22",
                "-x264-params", "rc-lookahead=6:sync-lookahead=0:bframes=0:ref=1:threads=1",
                "-threads", "1",
            ]
        else:
            v_enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "2"]
        cmd += [*v_enc, "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
    if audio:
        cmd += ["-c:a", "copy"] if audio_ok else ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, timeout=300)
    if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(dest)
    return True


def font(size):
    candidates = [
        Path("C:/Windows/Fonts/seguibl.ttf"),
        Path("C:/Windows/Fonts/ariblk.ttf"),
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]
    for p in candidates:
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default(size=size)


def frame_signature(image):
    im=image.convert('L').resize((17,16),Image.Resampling.LANCZOS)
    values=list(getattr(im,'get_flattened_data',im.getdata)());bits=0
    for y in range(16):
        for x in range(16):bits=(bits<<1)|int(values[y*17+x]>values[y*17+x+1])
    return f'{bits:064x}'


def _score_frame(im, index=0, has_candidates=False):
    """Score a thumbnail frame for sharpness, exposure, center focus, and vibrancy."""
    small = im.resize((270, 480), Image.Resampling.BILINEAR)
    gray = small.convert("L")
    histogram = gray.histogram()
    pixels = small.width * small.height
    dark_ratio = sum(histogram[:24]) / pixels
    bright_ratio = sum(histogram[236:]) / pixels
    clipped = dark_ratio + bright_ratio
    mean_luma = ImageStat.Stat(gray).mean[0]
    std_luma = ImageStat.Stat(gray).stddev[0]

    # Sharpness & center-subject detail (middle 60% of the frame, avoiding top/bottom HUD).
    edges = gray.filter(ImageFilter.FIND_EDGES)
    edge_mean = ImageStat.Stat(edges).mean[0]
    cw, ch = small.width, small.height
    center_box = (int(cw * 0.18), int(ch * 0.20), int(cw * 0.82), int(ch * 0.78))
    center_edges = ImageStat.Stat(edges.crop(center_box)).mean[0]
    center_std = ImageStat.Stat(gray.crop(center_box)).stddev[0]
    saturation = ImageStat.Stat(small.convert("HSV").getchannel("S")).mean[0]

    dark_penalty = max(0.0, 52.0 - mean_luma) * 1.4 + max(0.0, dark_ratio - 0.35) * 120.0
    blowout_penalty = max(0.0, mean_luma - 215.0) * 1.2 + max(0.0, bright_ratio - 0.28) * 100.0
    clipped_penalty = max(0.0, clipped - 0.42) * 90.0
    exposure_penalty = abs(mean_luma - 122.0) * 0.18

    # Letterbox / black-bar penalty (top and bottom bands being near-black).
    band = max(2, int(ch * 0.08))
    bar_luma = (ImageStat.Stat(gray.crop((0, 0, cw, band))).mean[0] + ImageStat.Stat(gray.crop((0, ch - band, cw, ch))).mean[0]) / 2
    letterbox_penalty = max(0.0, 14.0 - bar_luma) * 5.5 if mean_luma > 40 else 0.0

    # Cheap face/subject proxy: share of skin-toned pixels in the centre of the frame.
    hsv = small.crop(center_box).convert("HSV")
    hh = hsv.getchannel("H").histogram()
    ss = hsv.getchannel("S").histogram()
    vv = hsv.getchannel("V").histogram()
    skin_hue = sum(hh[0:26]) / max(1, sum(hh))
    skin_mid_sat = sum(ss[40:180]) / max(1, sum(ss))
    skin_bright = sum(vv[70:245]) / max(1, sum(vv))
    skin_score = min(1.0, skin_hue * skin_mid_sat * skin_bright * 2.2)

    # Motion-blur penalty: very low edge detail in the center indicates a blurry/transition frame.
    blur_penalty = max(0.0, 14.0 - center_edges) * 1.8

    return (
        skin_score * 20.0
        - letterbox_penalty
        - blur_penalty
        + std_luma * 0.75
        + center_std * 0.72
        + edge_mean * 0.25
        + center_edges * 0.65
        + gray.entropy() * 11.0
        + saturation * 0.16
        - exposure_penalty
        - dark_penalty
        - blowout_penalty
        - clipped_penalty
        + (max(0, 16 - index * 3) if has_candidates else 0)
    )


def has_top_text_banner(im):
    """Detect whether a vertical clip already has a crisp burned-in top hook banner (white stroked text)."""
    try:
        small = im.resize((270, 480), Image.Resampling.BILINEAR)
        cw, ch = small.width, small.height
        # Upper hook banner zone (y=6%..27%, centered x=8%..92%)
        roi = small.crop((int(cw * 0.08), int(ch * 0.06), int(cw * 0.92), int(ch * 0.27)))
        gray = roi.convert("L")
        edges = gray.filter(ImageFilter.FIND_EDGES)
        hist = gray.histogram()
        total = max(1, roi.width * roi.height)
        pure_dark = sum(hist[:35]) / total
        edge_mean = ImageStat.Stat(edges).mean[0]
        # Count crisp horizontal black<->white stroke transitions (signature of burned-in hook banners)
        px = list(getattr(gray, "get_flattened_data", gray.getdata)())
        w, h = gray.size
        sharp_jumps = 0
        for y in range(0, h, 2):
            row = px[y * w : (y + 1) * w]
            for x in range(1, w):
                if abs(row[x] - row[x - 1]) >= 140:
                    sharp_jumps += 1
        jump_rate = sharp_jumps / max(1, (h // 2) * w)
        return jump_rate >= 0.006 and edge_mean >= 15.0 and pure_dark >= 0.012
    except Exception:
        return False


def make_cover(
    video,
    directory,
    info,
    text,
    selected=None,
    candidates=None,
    plain=False,
    excluded_signatures=None,
    auto_plain_on_banner=True,
):
    directory = Path(directory)
    if not shutil.which("ffmpeg"):
        raise ValueError("FFmpeg is missing. Install it and add it to PATH.")
    cloud = os.name != "nt" and bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))
    moments = (
        [selected]
        if selected is not None
        else list(candidates or [info["duration"] * p for p in (0.12, 0.3, 0.5, 0.7, 0.85)])
    )
    if cloud and selected is None and len(moments) > 4:
        moments = moments[:4]
    best = None
    for index, t in enumerate(moments):
        frame = directory / f"frame-{index}.jpg"
        t = max(0, min(float(t), info["duration"] - 0.1))
        in_threads = ["-threads", "1"] if cloud else []
        p = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                *in_threads,
                "-ss",
                str(t),
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(frame),
            ],
            capture_output=True,
            timeout=45,
        )
        if p.returncode or not frame.exists():
            continue
        with Image.open(frame) as source:
            im = source.convert("RGB").copy()
        frame.unlink(missing_ok=True)
        signature=frame_signature(im)
        if any((int(signature,16)^int(old,16)).bit_count()<=8 for old in (excluded_signatures or [])):
            im.close()
            continue
        score = _score_frame(im, index=index, has_candidates=bool(candidates))
        if best is None or score > best[0]:
            if best is not None:
                try:
                    best[1].close()
                except Exception:
                    pass
            best = (score, im, t, signature)
        else:
            im.close()
    if best is None:
        raise ValueError("No fresh distinct thumbnail frame was found. The previous thumbnails are preserved." if excluded_signatures else "Could not extract a cover frame.")
    (directory/'frame-signature.txt').write_text(best[3],encoding='utf-8')
    use_plain = bool(plain) or (bool(auto_plain_on_banner) and has_top_text_banner(best[1]))
    if use_plain:
        src_w, src_h = best[1].size
        if src_h >= src_w:
            canvas = ImageOps.fit(best[1], (1080, 1920), method=Image.Resampling.LANCZOS)
        else:
            canvas = ImageOps.pad(best[1], (1080, 1920), method=Image.Resampling.LANCZOS, color="black")
        canvas = ImageEnhance.Brightness(canvas).enhance(1.03)
        canvas = ImageEnhance.Contrast(canvas).enhance(1.10)
        canvas = ImageEnhance.Color(canvas).enhance(1.16)
        canvas = canvas.filter(ImageFilter.UnsharpMask(radius=1.2, percent=125, threshold=3))
        canvas.save(directory/'cover.jpg', quality=92, optimize=True)
        return round(best[2], 3)

    canvas = ImageOps.fit(best[1], (1080, 1920), method=Image.Resampling.LANCZOS)
    canvas = ImageEnhance.Brightness(canvas).enhance(1.03)
    canvas = ImageEnhance.Contrast(canvas).enhance(1.10)
    canvas = ImageEnhance.Color(canvas).enhance(1.15)
    canvas = canvas.filter(ImageFilter.UnsharpMask(radius=1.2, percent=125, threshold=3))

    # Clean bottom vignette so center gameplay/action & top overlays stay bright and unobstructed.
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)
    for y in range(1120, 1920):
        ratio = (y - 1120) / 800.0
        alpha = int(232 * (ratio ** 1.25))
        draw_ov.line((0, y, 1080, y), fill=(6, 10, 18, alpha))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay)

    clean_text = " ".join(str(text or "").split()).strip()
    if clean_text:
        upper = clean_text.upper()
        # Keep short numbered tokens like "GTA 6" together on one line.
        upper_nb = re.sub(r"\b(GTA|PART|DAY|TOP)\s+(\d+|VI|IV|V)\b", "\\1\u00a0\\2", upper)
        font_size = 76 if len(upper) <= 34 else (68 if len(upper) <= 46 else 62)
        wrap_width = 17 if font_size >= 72 else (19 if font_size >= 66 else 21)
        lines = textwrap.wrap(upper_nb, width=wrap_width, break_long_words=False)[:3]
        # Avoid tiny orphan last line (e.g. 1 short word) by rebalancing with the previous line when it fits.
        if len(lines) >= 2 and len(lines[-1]) <= 6 and len(lines[-2]) + 1 + len(lines[-1]) <= wrap_width + 3:
            lines[-2] = lines[-2] + " " + lines[-1]
            lines.pop()
        lines = [ln.replace("\u00a0", " ") for ln in lines]
        fnt = font(font_size)
        line_h = int(font_size * 1.24)
        total_h = len(lines) * line_h
        start_y = min(1660 - total_h, max(1340, 1520 - total_h // 2))

        shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_layer)
        text_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        text_draw = ImageDraw.Draw(text_layer)

        for idx, line in enumerate(lines):
            bbox = text_draw.textbbox((0, 0), line, font=fnt, stroke_width=6)
            tw = bbox[2] - bbox[0]
            x = max(56, (1080 - tw) // 2)
            y = start_y + idx * line_h
            # Soft drop shadow
            shadow_draw.text((x, y + 8), line, font=fnt, fill=(0, 0, 0, 210), stroke_width=8, stroke_fill=(0, 0, 0, 210))
            # Accent punch color on the focal last line when multi-line (classic high-CTR Shorts look)
            fill = "#FFE600" if (len(lines) >= 2 and idx == len(lines) - 1) else "#FFFFFF"
            text_draw.text((x, y), line, font=fnt, fill=fill, stroke_width=6, stroke_fill="#0B1018")

        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=6))
        canvas = Image.alpha_composite(canvas, shadow_layer)
        canvas = Image.alpha_composite(canvas, text_layer)

    canvas.convert("RGB").save(directory / "cover.jpg", quality=91, optimize=True)
    return round(best[2], 3)
