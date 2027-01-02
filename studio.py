"""Local, review-first clipping. No paid API calls or automatic publishing."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid

from flask import abort, jsonify, request, send_file

from content import metadata, probe, make_cover, _display_dimensions
from engagement import Engagement, features, predict
from studio_campaign import campaign_plan, topic_match, check_campaign
from sound_effects import catalog as sound_catalog,validate_events,suggest_events,audio_graph
from caption_styles import (
    reveal_cues,
    DYNAMIC_STYLES,
    ALL_STYLES,
    ACTIVE_HIGHLIGHT_STYLES,
    MIXED_CASE_STYLES,
    preset_appearance,
    reserve_caption_style,
    font_for_style,
)
from music_beats import detect_beats,music_block_reason,settings as music_settings,track_path,relative_beats
import wave
import numpy as np

from zoom_cuts import zoom_allowed,zoom_block_reason,zoom_policy,plan_zoom_cuts,crop_graph

MIN_SOURCE_UPLOAD_BYTES = 64 * 1024
SOURCE_UPLOAD_BYTES = 10 * 1024**3
EXPORT_RESERVE_BYTES = 250 * 1024**2
UPLOAD_OVERHEAD_BYTES = 1024**2
render_context=threading.local()
_encoder_cache = None
_encoder_lock = threading.Lock()


def _render_threads():
    if _is_low_ram_cloud():
        return "1"
    return str(min(8, max(2, (os.cpu_count() or 4) // 2)))


def detect_video_encoder():
    """Return best working H.264 encoder (GPU if available, else h264_mf on Windows / libx264 on Linux)."""
    global _encoder_cache
    if _encoder_cache is not None:
        return _encoder_cache
    with _encoder_lock:
        if _encoder_cache is not None:
            return _encoder_cache
        linux_x264 = ("libx264", ["-preset", "veryfast", "-crf", "20", "-profile:v", "high"])
        try:
            out = subprocess.check_output(
                ["ffmpeg", "-hide_banner", "-encoders"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except Exception:
            _encoder_cache = ("h264_mf", []) if os.name == "nt" else linux_x264
            return _encoder_cache
        available = {
            name for name in ("h264_nvenc", "h264_amf", "h264_qsv", "h264_mf", "libx264")
            if f" {name} " in out
        }
        for name, extra in (
            ("h264_nvenc", ["-preset", "p6", "-rc", "vbr", "-cq", "17", "-profile:v", "high"]),
            ("h264_amf", ["-quality", "quality", "-profile:v", "high"]),
            ("h264_qsv", ["-preset", "slower", "-profile:v", "high"]),
        ):
            if name not in available:
                continue
            try:
                p = subprocess.run(
                    [
                        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                        "-f", "lavfi", "-i", "testsrc=size=128x128:rate=30:duration=0.1",
                        "-c:v", name, *extra, "-pix_fmt", "yuv420p", "-f", "null", "-",
                    ],
                    capture_output=True,
                    timeout=8,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                if p.returncode == 0:
                    _encoder_cache = (name, extra)
                    return _encoder_cache
            except Exception:
                continue
        if os.name == "nt" and "h264_mf" in available:
            _encoder_cache = ("h264_mf", ["-profile:v", "high"])
        elif "libx264" in available:
            _encoder_cache = (
                ("libx264", ["-preset", "slow", "-crf", "17", "-profile:v", "high"])
                if os.name == "nt"
                else linux_x264
            )
        else:
            _encoder_cache = ("h264_mf", []) if os.name == "nt" else linux_x264
        return _encoder_cache


class RenderCancelled(Exception):pass


def check_render_cancelled():
    event=getattr(render_context,'cancel',None)
    if event and event.is_set():raise RenderCancelled()


def squidswift_executable():
    base=os.environ.get('LOCALAPPDATA')
    path=Path(base)/'Programs'/'SquidSwift'/'swiftframe.exe' if base else None
    return path if path and path.is_file() else None


def check_source_size(size):
    if size < MIN_SOURCE_UPLOAD_BYTES or size > SOURCE_UPLOAD_BYTES:
        raise ValueError("Choose a source video between 64 KB and 10 GB.")


def run(command, cwd=None, timeout=600):
    check_render_cancelled()
    win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        event=getattr(render_context,'cancel',None)
        if event is None:
            result = subprocess.run(command, cwd=cwd, capture_output=True, timeout=timeout,
                                    encoding="utf-8", errors="replace", creationflags=win_flags)
        else:
            process=subprocess.Popen(command,cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf-8',errors='replace',creationflags=win_flags)
            started=time.monotonic()
            try:
                while True:
                    check_render_cancelled()
                    if time.monotonic()-started>=timeout:raise subprocess.TimeoutExpired(command,timeout)
                    try:
                        stdout,stderr=process.communicate(timeout=.2);break
                    except subprocess.TimeoutExpired:continue
                result=subprocess.CompletedProcess(command,process.returncode,stdout,stderr)
            except BaseException:
                if process.poll() is None:
                    process.terminate()
                    try:process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:process.kill();process.communicate()
                raise
    except FileNotFoundError:
        raise ValueError(f"Required local tool {command[0]} was not found. Restart CutVelo with the current launcher; install FFmpeg if it remains unavailable.") from None
    check_render_cancelled()
    if result.returncode:
        raise ValueError("Local tool failed. " + result.stderr[-1200:])
    return result.stdout


def inspect_source(path):
    data = json.loads(run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], timeout=45))
    stream = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    duration = float(data.get("format", {}).get("duration", 0))
    if not stream or not math.isfinite(duration) or duration < 3:
        raise ValueError("Choose a readable video at least three seconds long.")
    disp_w, disp_h = _display_dimensions(stream)
    return {"duration": duration, "width": disp_w, "height": disp_h,
            "frame_rate": stream.get("avg_frame_rate") or stream.get("r_frame_rate", "30/1"),
            "audio": any(s["codec_type"] == "audio" for s in data["streams"])}


def _is_low_ram_cloud() -> bool:
    """Return True when running on a RAM-constrained cloud container (e.g. Render 512MB free tier)."""
    if os.name == "nt":
        return False
    if str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() in ("1", "true", "yes"):
        return False
    if not (os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN")):
        return False
    try:
        for cg in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
            p = Path(cg)
            if p.is_file():
                raw = p.read_text().strip()
                if raw.isdigit() and int(raw) < 1_500_000_000:
                    return True
    except Exception:
        pass
    return bool(os.environ.get("RENDER"))


def _high_quality_4k_enabled() -> bool:
    """Enable 4K UHD (2160x3840) @ 60fps + Lifelike HDR on Local PC and upgraded High-RAM servers."""
    if _is_low_ram_cloud():
        return False
    if str(os.environ.get("CUTVELO_4K") or "").strip().lower() in ("0", "false", "no", "off"):
        return False
    return True


def export_quality(info):
    try:
        rate=Fraction(str(info.get('frame_rate','30/1')))
        if rate<=0:rate=Fraction(30)
    except (ValueError,ZeroDivisionError):rate=Fraction(30)
    # Shared Shorts/Reels delivery profile. Preserve common and fractional source rates.
    if _is_low_ram_cloud():
        rate=max(Fraction(23),min(Fraction(30),rate))
        return {'width':720,'height':1280,'video_bitrate':'6M','audio_bitrate':'192k','frame_rate':str(rate)}
    if _high_quality_4k_enabled():
        return {'width':2160,'height':3840,'video_bitrate':'48M','audio_bitrate':'256k','frame_rate':'60'}
    rate=max(Fraction(23),min(Fraction(60),rate))
    is_4k=(
        min(info.get('width',0),info.get('height',0))>=2160
        and max(info.get('width',0),info.get('height',0))>=3840
        and not os.environ.get('RENDER')
    )
    return {'width':2160 if is_4k else 1080,'height':3840 if is_4k else 1920,'video_bitrate':'48M' if is_4k else '24M','audio_bitrate':'256k','frame_rate':str(rate)}


def parse_srt(text, duration):
    import html as _html
    from transcript_quality import is_hallucinated_segment

    if len(text) > 2_000_000:
        raise ValueError("Transcript is too large (maximum 2 MB of text).")
    cleaned_src = text.lstrip("\ufeff").replace("\r", "").strip()
    if not cleaned_src:
        raise ValueError("No valid SRT subtitles were found.")

    def seconds(value):
        parts = value.strip().replace(",", ".").split(":")
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        raise ValueError("Invalid subtitle timestamp.")

    ts_tok = r"((?:\d{1,}:)?\d{1,2}:\d{2}[,.]\d{2,3})"
    pattern = re.compile(rf"{ts_tok}\s*-->\s*{ts_tok}[^\n]*\n(.+)", re.S)
    dur_f = max(0.05, float(duration))
    cues = []
    saw_timing = False
    out_of_range = 0
    for block in re.split(r"\n\s*\n", cleaned_src):
        b_strip = block.strip()
        if not b_strip or b_strip.upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        match = pattern.search(b_strip)
        if not match:
            continue
        saw_timing = True
        raw_start, raw_end = seconds(match[1]), seconds(match[2])
        if raw_end <= 0 or raw_start >= dur_f:
            out_of_range += 1
            continue
        start = round(max(0.0, raw_start), 3)
        end = round(min(dur_f, raw_end), 3)
        if end <= start:
            out_of_range += 1
            continue
        body_clean = _html.unescape(re.sub(r"<[^>]+>", "", match[3]))
        words = " ".join(body_clean.split()).strip()
        if not words or is_hallucinated_segment(words):
            continue
        cues.append({"start": start, "end": end, "text": words})
    if not cues:
        if saw_timing and out_of_range:
            raise ValueError("Subtitle timings must be inside the source video.")
        raise ValueError("No valid SRT subtitles were found.")
    cues.sort(key=lambda c: (c["start"], c["end"]))
    return cues


def normalized_cues(data, duration, keep_word_times=False):
    """Accept Voyager word-time transcripts, Groq/Whisper word+segment output, or segment-style local output."""
    from transcript_quality import clean_and_repair_words

    if isinstance(data.get("transcript"), dict):
        data = data["transcript"]
    raw_segments = data.get("segments") if isinstance(data.get("segments"), list) else None
    raw_words = data.get("words") if isinstance(data.get("words"), list) else None
    if not raw_words:
        raw_words = raw_segments or data.get("tokens") or []

    dur_f = max(0.05, float(duration))
    words = clean_and_repair_words(raw_words, raw_segments=raw_segments, duration=dur_f)
    cues, group = [], []
    sent_end_re = re.compile(r"[.!?][\"'\u201d\u2019)]*$")
    for w in words:
        text = w["text"]
        start = w["start"]
        end = min(w["end"], dur_f)
        if not text or end <= start:
            continue
        if group and (
            start - group[0]["start"] > 1.8
            or start - group[-1]["end"] > 0.45
            or len(group) >= 4
            or bool(sent_end_re.search(group[-1]["text"]))
        ):
            cues.append({
                "start": round(group[0]["start"], 3),
                "end": round(group[-1]["end"], 3),
                "text": " ".join(x["text"] for x in group),
            })
            if keep_word_times:
                cues[-1]["words"] = list(group)
            group = []
        group.append({"start": round(start, 3), "end": round(end, 3), "text": text})
    if group:
        cues.append({
            "start": round(group[0]["start"], 3),
            "end": round(group[-1]["end"], 3),
            "text": " ".join(x["text"] for x in group),
        })
        if keep_word_times:
            cues[-1]["words"] = list(group)
    if not cues:
        raise ValueError("No timed speech was detected. Import an SRT or add a moment manually.")
    return cues


_SLOW_OPENING_RE = re.compile(
    r"^(?:now that we|first[,]? we need|next[,]? we need|now onto|moving onto|up until now|so basically|alright guys|today we(?:'re| are) going to)\b",
    re.I,
)

_CLIFFHANGER_END_RE = re.compile(
    r"\b(?:now onto|onto the|let'?s try|let'?s test|let'?s see|about to (?:try|taste|rate|eat|cut|open|reveal)|"
    r"thumbs up[,]? thumbs down|would you have|what do you think|here we go|watch this|watch what happens|"
    r"ready to (?:try|taste|rate)|it all comes down to|time to (?:try|taste|rate|impress)|drumroll|moment of truth)\b",
    re.I,
)

_PAYOFF_END_RE = re.compile(
    r"\b(?:finally|turns out|that'?s why|never again|actually worked|won|lost|boom|crazy|insane|worth it|"
    r"lesson|twist|thumbs up|really good|very good|let'?s go|hot take|just wrong|didn'?t work|he likes it|"
    r"she likes it|now we'?re talking|that'?s sick|incredible|start eating|go to waste|take notes|10 out of 10)\b",
    re.I,
)


def trim_cliffhanger_tail(cues, start, end, duration, minimum=10.0, maximum=58.0):
    """Ensure a selected clip never stops on an unfinished setup/rating tease (extend to reaction or trim prior cue)."""
    if not cues:
        return round(start, 3), round(end, 3)
    ordered = sorted(cues, key=lambda c: float(c.get("start", 0.0)))
    inside = [idx for idx, c in enumerate(ordered) if float(c.get("end", 0.0)) > start + 0.15 and float(c.get("start", 0.0)) < end - 0.15]
    if not inside:
        return round(start, 3), round(end, 3)
    first_i, last_i = inside[0], inside[-1]

    def _is_cliff(idx):
        txt = str(ordered[idx].get("text") or "").strip()
        if _CLIFFHANGER_END_RE.search(txt):
            return True
        if txt.endswith("?") and idx + 1 < len(ordered) and float(ordered[idx + 1].get("start", 0.0)) - float(ordered[idx].get("end", 0.0)) <= 6.0:
            return True
        return False

    if not _is_cliff(last_i):
        return round(start, 3), round(end, 3)

    # First check if a crisp reaction/verdict lands within 8 seconds after last_i (and stays inside maximum)
    for k in range(last_i + 1, min(len(ordered), last_i + 5)):
        cand_end = min(float(duration), float(ordered[k].get("end", end)) + 0.25)
        if cand_end - start > maximum or cand_end - end > 8.5:
            break
        txt_k = str(ordered[k].get("text") or "").strip()
        if not _is_cliff(k) and (_PAYOFF_END_RE.search(txt_k) or re.search(r"[.!][\"'\u201d\u2019)]*$", txt_k)):
            return round(start, 3), round(cand_end, 3)

    # Otherwise trim back off the trailing cliffhanger setup onto the prior completed beat
    for k in range(last_i - 1, first_i - 1, -1):
        cand_end = min(float(duration), float(ordered[k].get("end", end)) + 0.22)
        if cand_end - start < max(6.0, minimum - 2.0):
            break
        if not _is_cliff(k):
            return round(start, 3), round(cand_end, 3)

    return round(start, 3), round(end, 3)


def suggest(cues, duration, campaign=None, approach='tight', excluded=None, source_context='', audio_energy=None, scout_refs=None):
    """Meaning- & format-aware suggestions with strict cold-open Scene Picker rules, dead-air/meta-transition trimming,
    3-angle speaker-voiced hook generation, whole-cue boundaries, and anti-cliffhanger endings."""
    from story_moments import (
        detect_content_profile,
        _DEPTH_MARKERS,
        _META_TRANSITION_RE as _SM_META_RE,
        score_opening_line,
        refine_clip_opening,
        normalize_hook_options,
    )

    if approach not in ('tight','balanced','loop','campaign'):raise ValueError('Choose a valid clipping approach.')
    if approach=='campaign' and (not campaign or not campaign.get('rules_complete')):raise ValueError('Campaign-guided clipping needs an attached campaign with its complete rules saved in Campaigns.')
    profile = detect_content_profile(cues, duration, campaign=campaign, filename=source_context, scout_refs=scout_refs)
    is_long_form = profile['content_type'] in ('podcast_interview', 'story_commentary')
    minimum = float(profile['min_sec'])
    maximum = float(profile['max_sec'])
    if approach == 'loop':
        minimum = max(min(10.0, duration), min(minimum, 12.0))
        maximum = min(duration, min(maximum, 24.0))
        target = max(minimum, min(maximum, 14.0))
    elif is_long_form:
        # Podcasts & long commentary need full 34-62s story arcs — never chop them into 16s fragments!
        sweet_lo, sweet_hi = float(profile['sweet_lo']), float(profile['sweet_hi'])
        target = round(0.5 * (sweet_lo + sweet_hi), 1)
    else:
        if approach=='tight' and not campaign:
            maximum=min(maximum,30.0)
        sweet_lo, sweet_hi = float(profile['sweet_lo']), float(profile['sweet_hi'])
        target=max(minimum,min(maximum,18.0 if approach in ('tight','campaign') else 32.0))
    punctuation=lambda text:bool(re.search(r'[.!?][\\"\'”’)]*$',text.strip())) and not text.rstrip().endswith(('...','…'))

    def _collect_candidates(strict_skip_meta: bool):
        found = []
        for i, cue in enumerate(cues):
            previous = cues[i - 1] if i else None
            # Do not begin inside an overlapping cue or an ongoing sentence.
            if previous and (previous['end'] > cue['start'] or
                    (cue['start'] - previous['end'] < .45 and not punctuation(previous['text']))): continue
            # Scene Picker Rule: never open on meta-transitions, throat-clearing, or mid-sentence lead-ins
            next_cue = cues[i + 1] if i + 1 < len(cues) else None
            prev_gap = (cue['start'] - previous['end']) if previous else 2.0
            open_eval = score_opening_line(
                cue['text'],
                prev_text=previous['text'] if previous else '',
                next_text=next_cue['text'] if next_cue else '',
                prev_gap=prev_gap,
            )
            if strict_skip_meta and open_eval['bad_open'] and len(cues) > 6 and any(
                tag in open_eval['issues'] for tag in ('meta_transition', 'unresolved_context', 'mid_sentence_continuation')
            ):
                continue
            # Prefer word timings when available: begin just before the first word,
            # but never clip an overlapping prior cue or an unfinished sentence.
            first_word = (cue.get('words') or [{}])[0]
            start = max(0, first_word.get('start', cue['start']) - .08, previous['end'] if previous else 0)
            limit = min(duration, start + maximum)
            endings = []
            for j in range(i, len(cues)):
                last = cues[j]
                if last['end'] > limit: break
                if last['end'] - start < minimum: continue
                following = cues[j + 1] if j + 1 < len(cues) else None
                if following and following['start'] < last['end']: continue
                gap = (following['start'] - last['end']) if following else duration - last['end']
                sentence = punctuation(last['text'])
                pause = gap >= .45
                # No arbitrary duration boundary through a cue or unfinished sentence.
                if not sentence and not pause and following: continue
                if re.search(r'\b(and|but|because|so|if|when|that|to|the|a|an|of|with|then)\W*$', last['text'], re.I): continue
                last_word = (last.get('words') or [{}])[-1]
                speech_end = last_word.get('end', last['end'])
                end = min(limit, speech_end + (.04 if approach == 'loop' else .22), following['start'] if following else duration)
                if not minimum <= end - start <= maximum: continue
                last_txt = last['text'].strip()
                cliff_end = bool(_CLIFFHANGER_END_RE.search(last_txt)) or (last_txt.endswith('?') and bool(following) and (following['start'] - last['end']) <= 6.0)
                meta_tail = bool(_SM_META_RE.search(last_txt))
                payoff_end = bool(_PAYOFF_END_RE.search(last_txt))
                confidence = 2 * int(sentence) + int(pause)
                end_score = confidence * 8 - abs((end - start) - target) * 0.45 - (24.0 if cliff_end else 0.0) - (22.0 if meta_tail else 0.0) + (8.0 if payoff_end and not cliff_end and not meta_tail else 0.0)
                endings.append((end_score, j, end, sentence, pause, cliff_end))
            if not endings: continue
            _, j, end, sentence, pause, cliff_end = max(endings, key=lambda x: x[0])

            # Surgically trim dead air, pauses, false starts, throat-clearing & meta-transitions at start
            # Pass only the local window slice [max(0,i-1):j+1] so 2-hour podcasts stay O(N) fast!
            local_slice = cues[max(0, i - 1) : j + 1]
            start, end, open_meta = refine_clip_opening(
                local_slice, start, end, duration, minimum=minimum, audio_energy=audio_energy
            )
            if end - start < max(4.0, minimum - 1.5):
                continue
            open_eval = open_meta.get('open_score') or open_eval

            sub_cues = [c for c in cues[i : j + 1] if float(c.get('end', 0.0)) > start + 0.05 and float(c.get('start', 0.0)) < end - 0.05]
            if not sub_cues:
                sub_cues = cues[i : j + 1]
            text = ' '.join(c['text'] for c in sub_cues)
            opening = (open_meta.get('opening_line') or sub_cues[0]['text']).strip(); reasons = []; hook = 0
            if sub_cues[0].get('words'):
                hook_text = ' '.join(w['text'] for w in sub_cues[0]['words'] if w['start'] >= start - 0.05 and w['start'] < start + 3.0)
                if not hook_text: hook_text = ' '.join(w['text'] for w in sub_cues[0]['words'][:6])
            else:
                count = max(1, math.ceil(len(opening.split()) * min(1, 3.0 / max(.1, sub_cues[0]['end'] - sub_cues[0]['start']))))
                hook_text = ' '.join(opening.split()[:count])
            if '?' in hook_text and len(hook_text.split()) >= 3:
                hook += 3; reasons.append('Opening question')
            if re.search(r'\b(wait|what|why|how|imagine|look|watch|never|actually|stop doing|don.t ever|remember when)\b', hook_text, re.I):
                hook += 2; reasons.append('Potential curiosity hook')
            if re.search(r'\b(no way|unexpected|unbelievable|secret|wrong|cannot|can.t|surprise|won|failed|plot twist|instant regret|best part|worst part)\b', hook_text, re.I):
                hook += 2; reasons.append('Opening surprise or stakes')
            if re.search(r'\b(truth|mistake|nobody|not what|everyone thinks|people think|the problem|the moment)\b', hook_text, re.I):
                hook += 2; reasons.append('Contrarian or curiosity-gap wording in opening')
            if re.search(r'\d|\b(percent|million|billion)\b', hook_text, re.I):
                hook += 1; reasons.append('Specific figure in opening; check context')
            contrast_sc = float(open_eval.get('contrast_score') or 0.0)
            tension_sc = float(open_eval.get('tension_score') or 0.0)
            if contrast_sc >= 3.0:
                hook += 4; reasons.append('Strong contrast/underdog cold open')
            if tension_sc >= 2.5:
                hook += 3; reasons.append('Strong tension/payoff opening anchor')
            if open_eval.get('self_contained'):
                hook += 2; reasons.append('Self-contained 2-4s cold open')
            if open_meta.get('reasons'):
                reasons.extend(open_meta['reasons'][:2])
            intro = bool(re.match(r'^(?:hello|hi everyone|hey guys|welcome|my name is|thanks for watching)\b', opening, re.I))
            slow_setup = bool(_SLOW_OPENING_RE.search(opening)) or bool(open_eval.get('bad_open'))
            if intro: hook = max(0, hook - 5); reasons.append('Greeting or introduction; weaker feed opening')
            if slow_setup: hook = max(0, hook - 5); reasons.append('Weak/meta-transition opening penalized')
            if len(opening.split()) < 3 or re.match(r'^(?:um|uh|huh|yeah|okay|ok|well)\b', opening, re.I):
                hook = max(0, hook - 3); reasons.append('Weak or context-dependent opening; review hook')
            if hook == 0: reasons.append('No strong opening signal; review hook')
            matches = topic_match(text, campaign)
            if campaign: reasons.append('Campaign topic words: ' + ', '.join(matches) if matches else 'No campaign topic words found; check relevance')
            if sentence: reasons.append('Sentence-ending cut')
            if pause: reasons.append('Speech pause after ending')
            if cliff_end: reasons.append('Possible unfinished cliffhanger ending; review payoff')
            reasons.append('Whole speech cues preserved; word-timed boundaries used where available. Review the final thought and visual action')
            if approach == 'loop': reasons.append('Loop-friendly tail: short hold after complete speech; check the replay transition')
            gaps = [{'start': a['end'], 'end': b['start']} for a, b in zip(sub_cues, sub_cues[1:]) if b['start'] - a['end'] >= .45]
            gap_seconds = sum(g['end'] - g['start'] for g in gaps)
            if gaps: reasons.append(f'{len(gaps)} transcript speech gap(s), {gap_seconds:.1f}s total; review pacing')
            words = re.findall(r"[\w']+", text.casefold())
            unique_ratio = len(set(words)) / max(1, len(words))
            clip_len = max(1.0, end - start)
            wps = len(words) / clip_len
            pacing_bonus = 2 if 2.0 <= wps <= 4.5 else 0
            tail_cues = sub_cues[max(0, len(sub_cues) - max(1, len(sub_cues) // 4)):]
            tail_text = ' '.join(c['text'] for c in tail_cues)
            last_cue_txt = str(sub_cues[-1].get('text') or '').strip() if sub_cues else ''
            payoff_score = min(4, int('!' in tail_text) * 2 + int('?' in tail_text) + int(bool(_PAYOFF_END_RE.search(tail_text))) * 2)
            if _SM_META_RE.search(last_cue_txt) or re.search(r'\b(like and subscribe|link in bio|moving on|anyway|so yeah|thanks for watching)\b', last_cue_txt, re.I):
                outro_penalty = 24
            elif re.search(r'\b(like and subscribe|link in bio|moving on|anyway|so yeah|thanks for watching)\b', tail_text, re.I):
                outro_penalty = 10
            else:
                outro_penalty = 0
            cliff_penalty = 16 if cliff_end else 0
            if payoff_score >= 2: reasons.append('Stronger closing payoff wording')
            if outro_penalty: reasons.append('Weak or outro-style ending; check where to trim')
            story_signals = sum(bool(re.search(p, text, re.I)) for p in (
                r'\b(because|so|therefore|that means)\b', r'\b(but|however|except)\b',
                r'\b(then|until|finally|turned out)\b', r'[.!?].{0,40}[.!?]'))
            depth_hits = sum(min(3, len(re.findall(p, text, re.I))) for p in _DEPTH_MARKERS)
            depth_score = min(12.0, depth_hits * 2.2)
            if depth_score >= 6.0:
                reasons.append('High meaning/narrative depth')
            curiosity = bool(re.search(r'\b(wait|what|why|how|turns out|guess what|the problem)\b', text, re.I))
            story_score = min(6, story_signals * 2)
            interest_score = min(4, int(curiosity) * 2 + int('!' in text) + int('?' in text))
            repetition_penalty = round(max(0, .48 - unique_ratio) * 10)
            if is_long_form and approach != 'loop':
                duration_fit_penalty = abs(clip_len - target) * 0.12
                sweet_spot_bonus = 7.0 if (float(profile['sweet_lo']) <= clip_len <= float(profile['sweet_hi'])) else 0.0
            else:
                duration_fit_penalty = abs(clip_len - target) * 0.18 + (max(0.0, clip_len - 26.0) * 0.35 if approach in ('tight', 'campaign') else 0.0)
                sweet_spot_bonus = 5.0 if (approach in ('tight', 'campaign') and 12.0 <= clip_len <= 24.0) else 0.0
            scout_bonus = 0.0
            playbook = (scout_refs or {}).get('playbook') or {}
            angle_kw = playbook.get('angle_keywords') or []
            if angle_kw:
                low_t = text.casefold()
                s_hits = sum(1 for kw in angle_kw if kw in low_t)
                scout_bonus = min(6.0, s_hits * 2.0)
            energy_bonus = 0.0; energy_quiet = 0.0; energy_info = None
            if audio_energy:
                from audio_energy import window_energy_score
                energy_info = window_energy_score(audio_energy, start, end)
                energy_bonus = energy_info['bonus'] * 1.35 + (3.5 if energy_info.get('opening_hot') else 0.0)
                energy_quiet = energy_info['quiet_penalty']
                if energy_info['spikes'] or energy_info['opening_hot']:
                    reasons.append(f"Audio energy: {energy_info['spikes']} reaction spike(s), +{energy_info['peak_above_db']:.1f} dB peak" + (', strong 1-2s opening' if energy_info['opening_hot'] else ''))
            cold_open_bonus = float(open_eval.get('total_open_score') or 0.0) * 1.6
            score = hook * 7 + cold_open_bonus + min(4, len(matches)) + story_score * 1.5 + depth_score + interest_score + payoff_score * 1.5 + pacing_bonus + energy_bonus + sweet_spot_bonus + scout_bonus + 2 * int(sentence) + int(pause) - min(6, gap_seconds / clip_len * 20) - 20 * intro - 10 * slow_setup - repetition_penalty - outro_penalty - cliff_penalty - duration_fit_penalty - energy_quiet
            reasons.append(f"Format: {profile['label']} · story {story_score}/6, depth {depth_score:.0f}/12, payoff {payoff_score}/4, pace {wps:.1f} w/s")
            creative_format = None
            if approach == 'campaign':
                from campaign_creative import score as creative_score
                bonus, creative_format = creative_score(sub_cues, opening, campaign)
                score += bonus
                reasons.append('Campaign-guided: ' + creative_format + '; tentative transcript signals, not a visual/music judgement')
                reasons.append('Preserve original dialogue/music, let reactions and punchlines land; review spoilers and the full campaign brief')
            idea_tag = 'contrast_underdog' if contrast_sc >= 3.0 else ('tension_story' if tension_sc >= 2.5 else 'story_arc')
            found.append({
                'creative_format': creative_format, 'id': uuid.uuid4().hex,
                'start': round(start, 3), 'end': round(end, 3),
                'opening_line': opening[:180], 'opening_trimmed_sec': open_meta.get('trimmed_sec') or 0.0,
                'idea_type': idea_tag,
                'reason': '; '.join(reasons), 'rank': score, 'hook_score': hook, 'content_type': profile['content_type'],
                'scout_referenced': len((scout_refs or {}).get('items') or []),
                'ending_review_required': True, 'campaign_matches': matches, 'feedback': 'unreviewed', 'crop_x': 50,
                'editing_approach': approach,
                'transcript_score': {'story': story_score, 'depth': round(depth_score, 1), 'interest': interest_score, 'repetition_penalty': repetition_penalty, 'unique_word_ratio': round(unique_ratio, 2)},
                'pacing_review': {'speech_gaps': gaps, 'gap_seconds': round(gap_seconds, 2),
                    'note': 'Transcript gaps may contain reactions or meaningful pauses. Review before removing them; words and internal timing are unchanged.'}
            })
        return found

    candidates = _collect_candidates(strict_skip_meta=True)
    if not candidates and cues:
        candidates = _collect_candidates(strict_skip_meta=False)
    if campaign and campaign.get('topics'):
        source_matches=topic_match(source_context,campaign)
        if source_matches:
            for c in candidates:
                if not c['campaign_matches']:
                    c['reason']+='; Source filename matches campaign topic words; scene relevance and approved assets still require review'
                    c['source_campaign_matches']=source_matches
        else:candidates=[c for c in candidates if c['campaign_matches']]
    # Exclude reviewed regions BEFORE choosing the next best five.
    candidates=[m for m in candidates if all(max(0,min(m['end'],r['end'])-max(m['start'],r['start']))/min(m['end']-m['start'],r['end']-r['start'])<.25 for r in (excluded or []))]
    chosen=[]
    for candidate in sorted(candidates,key=lambda c:c['rank'],reverse=True):
        if all(max(0,min(candidate['end'],c['end'])-max(candidate['start'],c['start'])) /
               min(candidate['end']-candidate['start'],c['end']-c['start'])<.25 for c in chosen):chosen.append(candidate)
        if len(chosen)==5:break
    # Attach 3 speaker-voiced, filler-free hook angles + splice recommendations to each chosen moment
    for m in chosen:
        hook_bundle = normalize_hook_options(
            None, cues, m['start'], m['end'],
            idea_type=m.get('idea_type') or '',
        )
        m.update({
            'hook': hook_bundle['on_screen_hook'],
            'on_screen_hook': hook_bundle['on_screen_hook'],
            'spoken_hook': hook_bundle['spoken_hook'],
            'hook_banner_text': hook_bundle['on_screen_hook'],
            'selected_hook_angle': hook_bundle['selected_hook_angle'],
            'hook_options': hook_bundle['hook_options'],
            'splice_recommendation': hook_bundle['splice_recommendation'],
            'cold_open': hook_bundle['cold_open'],
            'title': hook_bundle['on_screen_hook'][:90],
        })
    return chosen


def validate_moment(body, duration):
    try:
        start, end = float(body["start"]), float(body["end"])
        crop_x = float(body.get("crop_x", 50))
        caption_size=float(body.get('caption_size',48));caption_y=float(body.get('caption_y',58.33))
    except (ValueError, TypeError, KeyError):
        raise ValueError("Enter start/end times in seconds and a crop position from 0 to 100.") from None
    if not all(math.isfinite(v) for v in (start, end, crop_x)) or not (0 <= start < end <= duration and 3 <= end-start <= 180 and 0 <= crop_x <= 100):
        raise ValueError("Choose a 3–180 second moment inside the source. Crop position must be 0–100.")
    feedback = body.get("feedback", "unreviewed")
    if feedback not in ("unreviewed", "keep", "reject"):
        raise ValueError("Choose Keep, Reject or Unreviewed.")
    if not math.isfinite(caption_size) or not 24<=caption_size<=80 or not math.isfinite(caption_y) or not 15<=caption_y<=85:
        raise ValueError('Caption size must be 24–80 and vertical position 15–85%.')
    color=body.get('caption_color','white')
    if color not in ('white','yellow'):raise ValueError('Choose white or yellow captions.')
    out = {"start": start, "end": end, "hook": str(body.get("hook", "Selected moment"))[:150],
            "feedback": feedback, "crop_x": crop_x, "note": str(body.get("note", ""))[:1000],
            'caption_size':caption_size,'caption_y':caption_y,'caption_color':color}
    if isinstance(body.get("selected_hook_angle"), str) and body["selected_hook_angle"].strip() in ("contrast_underdog", "curiosity_gap", "contrarian_identity"):
        out["selected_hook_angle"] = body["selected_hook_angle"].strip()
    if isinstance(body.get("on_screen_hook"), str) and body["on_screen_hook"].strip():
        from story_moments import sanitize_on_screen_hook
        clean_os = sanitize_on_screen_hook(body["on_screen_hook"], max_words=6)
        if clean_os:
            out["on_screen_hook"] = clean_os
            out["hook_banner_text"] = clean_os
            out["hook"] = clean_os
    if isinstance(body.get("spoken_hook"), str) and body["spoken_hook"].strip():
        from story_moments import sanitize_spoken_hook
        clean_sp = sanitize_spoken_hook(body["spoken_hook"], max_words=12)
        if clean_sp:
            out["spoken_hook"] = clean_sp
    if isinstance(body.get("cold_open"), dict):
        co = dict(body["cold_open"])
        co_clean = {"enabled": bool(co.get("enabled", False))}
        for k in ("cold_open_start", "cold_open_end"):
            if co.get(k) is not None:
                try:
                    fv = float(co[k])
                    if math.isfinite(fv) and fv >= 0.0:
                        co_clean[k] = round(fv, 2)
                except (TypeError, ValueError):
                    pass
        if co.get("teaser_text") is not None:
            co_clean["teaser_text"] = str(co["teaser_text"])[:44]
        if co.get("sfx_style") is not None:
            co_clean["sfx_style"] = str(co["sfx_style"])[:24]
        out["cold_open"] = co_clean
    elif body.get("cold_open") is False:
        out["cold_open"] = False
    return out


def caption_cues(cues, start, end):
    result = []
    for cue in cues:
        if cue["end"] <= start or cue["start"] >= end:
            continue
        cue_words = cue.get("words")
        if cue_words:
            in_slice = []
            for w in cue_words:
                ws, we = float(w["start"]), float(w["end"])
                ov = min(end, we) - max(start, ws)
                w_span = max(0.02, we - ws)
                w_mid = 0.5 * (ws + we)
                if ov >= 0.03 and (ov / w_span >= 0.35 or (start <= w_mid <= end)):
                    in_slice.append({
                        "start": max(0.0, ws - start),
                        "end": min(end, we) - start,
                        "text": w["text"],
                    })
            for i in range(0, len(in_slice), 6):
                grp = in_slice[i:i + 6]
                if grp and grp[-1]["end"] > grp[0]["start"]:
                    result.append({
                        "start": round(grp[0]["start"], 3),
                        "end": round(grp[-1]["end"], 3),
                        "text": " ".join(x["text"] for x in grp),
                    })
            continue
        a, b = max(start, cue["start"]) - start, min(end, cue["end"]) - start
        words = cue["text"].split()
        chunks = [" ".join(words[i:i + 6]) for i in range(0, len(words), 6)]
        for i, text in enumerate(chunks):
            result.append({"start": a + (b - a) * i / len(chunks), "end": a + (b - a) * (i + 1) / len(chunks), "text": text})
    return result


def srt_text(cues):
    def timestamp(seconds):
        ms = round(seconds*1000); s, ms = divmod(ms,1000); m, s = divmod(s,60); h, m = divmod(m,60)
        return f"{h:02}:{m:02}:{s:02},{ms:03}"
    return "\n\n".join(f"{i+1}\n{timestamp(c['start'])} --> {timestamp(c['end'])}\n{c['text']}" for i,c in enumerate(cues))+"\n"


def render_pair(source, moment, folder, with_captions=True):
    folder.mkdir(parents=True, exist_ok=True)
    silence_note = None
    orig_source = source
    trimmed_path = None
    original_audio = None
    # Detect facecam on the ORIGINAL source before silence-trim replaces video/duration.
    orig_moment = moment
    plan = source.get('campaign')
    src_w = int(source.get('info', {}).get('width', 0) or 0)
    src_h = int(source.get('info', {}).get('height', 0) or 0)
    facecam = None
    use_split_screen = False
    fc_override = str(moment.get('facecam_corner') or 'auto').strip().lower()
    _req_fm_pre = str(moment.get('framing_mode') or 'auto').strip().lower()
    if src_w > src_h and src_w >= 640 and fc_override != 'off' and _req_fm_pre not in ('fit', 'podcast_hybrid', 'vlog_action') and moment.get('streamer_split', True) is not False and (not plan or plan.get('layout') != 'fit') and not moment.get('auto_reframe'):
        try:
            from streamer_cover import detect_facecam, is_gaming_source, clip_has_corner_facecam, manual_facecam_box
            if fc_override in ('top-left', 'top-right', 'bottom-left', 'bottom-right'):
                cached_fc = source.get('facecam')
                if cached_fc and cached_fc.get('corner') == fc_override:
                    facecam = cached_fc
                else:
                    auto_fc = detect_facecam(source['video'], moment['start'], moment['end'], folder, source_duration=source.get('info', {}).get('duration'))
                    if auto_fc and auto_fc.get('corner') == fc_override:
                        facecam = auto_fc
                        orig_source['facecam'] = auto_fc
                    else:
                        facecam = manual_facecam_box(src_w, src_h, fc_override)
            elif is_gaming_source(source, moment=moment, cues=source.get('cues')):
                facecam = source.get('facecam')
                if not facecam:
                    facecam = detect_facecam(source['video'], moment['start'], moment['end'], folder, source_duration=source.get('info', {}).get('duration'))
                    if facecam:
                        orig_source['facecam'] = facecam
                if facecam and not clip_has_corner_facecam(source['video'], moment['start'], moment['end'], facecam, folder):
                    facecam = None
        except Exception:
            facecam = None
        use_split_screen = bool(facecam)

    try:
        if moment.get('trim_silence') and source.get('cues'):
            from silence_trim import detect_speech_segments, remap_cues, trim_video_to_segments
            orig_len = moment['end'] - moment['start']
            segments = detect_speech_segments(source['cues'], moment['start'], moment['end'])
            kept_len = sum(e - s for s, e in segments)
            if orig_len - kept_len >= 0.8 and kept_len >= 3.0:
                trimmed_path = folder / 'trimmed-source.mp4'
                new_len = trim_video_to_segments(source['video'], moment['start'], segments, trimmed_path, has_audio=source['info']['audio'])
                remapped = remap_cues(source['cues'], segments, moment['start'])
                new_info = dict(source.get('info') or {}, duration=round(new_len, 3))
                source = dict(source, video=str(trimmed_path), cues=remapped, info=new_info)
                # Sound-effect, zoom and song timings were set against the untrimmed cut, so they would drift.
                dropped = [k for k in ('sfx', 'zoom_cuts', 'music') if moment.get(k)]
                moment = dict(moment, start=0.0, end=round(new_len, 3), sfx=[], zoom_cuts=[], music=None)
                if isinstance(moment.get('cold_open'), dict) and moment['cold_open'].get('enabled'):
                    try:
                        from story_moments import find_payoff_splice_window
                        remapped_sp = find_payoff_splice_window(remapped, 0.0, round(new_len, 3))
                        co_upd = dict(moment['cold_open'])
                        if remapped_sp:
                            co_upd['cold_open_start'] = remapped_sp['clip_rel_start']
                            co_upd['cold_open_end'] = remapped_sp['clip_rel_end']
                        else:
                            co_upd.pop('cold_open_start', None)
                            co_upd.pop('cold_open_end', None)
                        moment['cold_open'] = co_upd
                    except Exception:
                        pass
                silence_note = f"Silence trim removed {orig_len - kept_len:.1f}s of dead air across {len(segments)} speech segment(s)."
                if dropped:
                    silence_note += " Timed " + ", ".join(dropped) + " were skipped because trimming changes the timeline."
        low_ram_cloud = _is_low_ram_cloud()
        quality=export_quality(inspect_source(source['video']))
        from render_enhancements import settings as enhancement_settings,filters as enhancement_filters
        req_fps = 30 if (low_ram_cloud or int(moment.get('fps') or 60) < 60) else 60
        fin_in = {**(moment.get('finishing') or {}), 'fps': req_fps}
        if low_ram_cloud:
            fin_in['optical_flow'] = False
        finishing=enhancement_settings(fin_in,source.get('campaign'),default_smart_hdr=not low_ram_cloud)
        quality.update(frame_rate=str(req_fps),finishing=finishing)
        width,height=quality['width'],quality['height']
        canvas_scale=width/1080
        (folder/'quality.json').write_text(json.dumps(quality,indent=2),encoding='utf-8')
        framing_mode = str(moment.get('framing_mode') or 'auto').strip().lower()
        if framing_mode not in ('auto', 'vlog_action', 'podcast_hybrid', 'fit', 'crop'):
            framing_mode = 'auto'
        edge_text_note = None
        if framing_mode == 'fit' or (plan and plan.get('layout') == 'fit'):
            moment['render_variant'] = 'fit'
            use_split_screen = False
        elif framing_mode in ('podcast_hybrid', 'vlog_action'):
            moment['render_variant'] = 'crop'
            use_split_screen = False
        elif framing_mode == 'auto' and src_w > src_h and src_w >= 640 and not use_split_screen:
            try:
                from auto_reframe import detect_burned_edge_text
                edge_res = detect_burned_edge_text(source['video'], moment['start'], moment['end'])
                if edge_res.get('has_edge_text'):
                    moment['render_variant'] = 'fit'
                    edge_text_note = edge_res.get('reason') or "Pre-existing side text detected — auto-switched to Full Screen + Blended Background."
            except Exception:
                pass
        is_fit_render = (moment.get('render_variant') == 'fit') or bool(plan and plan.get('layout') == 'fit')

        # Run Active-Speaker, Vlog/Action & Hybrid Blended-BG Reframe analysis before building captions so
        # intertwined Blended Full-Frame shots automatically place captions in the clean lower zone.
        crop_x = float(moment.get('crop_x', 50))
        crop = f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height}:(iw-ow)*{crop_x/100}:(ih-oh)/2,setsar=1"
        has_wide_shots = False
        reframe_note = None
        allow_hybrid_wide = (framing_mode in ('auto', 'vlog_action', 'podcast_hybrid'))
        auto_reframe_on = (not is_fit_render) and src_w > src_h and src_w >= 640 and not use_split_screen and (
            framing_mode in ('podcast_hybrid', 'vlog_action')
            or moment.get('auto_reframe') is True
            or moment.get('auto_reframe') is not False
        )
        if auto_reframe_on and (not source.get('campaign') or source['campaign'].get('layout') != 'fit'):
            from auto_reframe import analyze_crop, dynamic_crop_filter
            reframe = analyze_crop(
                source['video'],
                moment['start'],
                moment['end'],
                allow_hybrid_wide=allow_hybrid_wide,
                framing_mode=framing_mode,
            )
            keyframes = reframe.get('keyframes') or []
            shots = reframe.get('shots') or []
            has_wide_shots = allow_hybrid_wide and any(sh.get('mode') == 'wide' for sh in shots)
            crop = dynamic_crop_filter(
                width,
                height,
                keyframes,
                crop_x,
                shots=shots,
                allow_wide_overlay=allow_hybrid_wide,
                full_frame_wide=True,
            )
            (folder / 'auto-reframe.json').write_text(json.dumps(reframe, indent=2), encoding='utf-8')
            wide_cnt = sum(1 for sh in shots if sh.get('mode') == 'wide') if allow_hybrid_wide else 0
            if reframe.get('vlog_action_used'):
                reframe_note = (
                    f"Vlog & Action body-priority reframe applied ({len(shots)} beat(s), "
                    f"{wide_cnt} full-frame action cut(s), median X={reframe['crop_x']}%)."
                )
            elif reframe.get('active_speaker_used'):
                reframe_note = (
                    f"Active-speaker podcast reframe applied ({reframe.get('speakers_detected', 2)} speakers, "
                    f"{len(shots)} turn(s), {wide_cnt} blended full-frame cut(s))."
                )
            else:
                reframe_note = (
                    f"Scene-cut auto-reframe applied ({len(shots) or len(keyframes)} shot(s), "
                    f"{wide_cnt} blended full-frame cut(s), median X={reframe['crop_x']}%)."
                )
            try:
                from streamer_cover import release_memory
                release_memory()
            except Exception:
                pass

        mini_edit_cfg = moment.get('mini_edit') if isinstance(moment.get('mini_edit'), dict) and moment.get('mini_edit', {}).get('enabled') else None
        if mini_edit_cfg and mini_edit_cfg.get('pure_no_captions'):
            with_captions = False
        caption_density = str(moment.get('caption_density') or 'full').strip().lower()
        if caption_density not in ('full', 'keywords'):
            caption_density = 'full'
        cues = caption_cues(source.get("cues", []), moment["start"], moment["end"]) if with_captions else []
        if mini_edit_cfg and mini_edit_cfg.get('hide_captions_after_drop', True) and isinstance(mini_edit_cfg.get('drop_time'), (int, float)):
            cutoff = max(0.5, float(mini_edit_cfg['drop_time']) - 0.04)
            cues = [dict(c, end=min(float(c['end']), cutoff)) for c in cues if float(c['start']) < cutoff - 0.05]
        (folder / "captions.srt").write_text(srt_text(cues), encoding="utf-8")
        style=moment.get('caption_style','standard')
        caption_source=source.get('cues',[])
        if with_captions and style in DYNAMIC_STYLES and source.get('transcript_origin','').startswith('Local') and not any(c.get('words') for c in caption_source):
            search_dirs = [folder.parent, Path(source['video']).parent]
            saved = []
            for sd in search_dirs:
                if sd.is_dir():
                    saved.extend(sd.glob('transcript-*/transcript.json'))
            saved = sorted(set(saved), key=lambda p: p.stat().st_mtime, reverse=True)
            if saved:
                try:
                    recovered=normalized_cues(json.loads(saved[0].read_text(encoding='utf-8-sig')),source['info']['duration'],keep_word_times=True)
                    text=lambda items:''.join(''.join(c['text'].split()) for c in items)
                    if text(recovered)==text(caption_source):caption_source=recovered
                except (OSError,ValueError,KeyError,TypeError):pass
        if with_captions and caption_density == 'keywords':
            from caption_styles import keyword_cues
            visual_cues = keyword_cues(caption_source, moment['start'], moment['end'], preserve_case=(style in MIXED_CASE_STYLES))
        else:
            visual_cues=reveal_cues(caption_source,moment['start'],moment['end'],preserve_case=(style in MIXED_CASE_STYLES)) if with_captions and style in DYNAMIC_STYLES else cues
        if mini_edit_cfg and mini_edit_cfg.get('hide_captions_after_drop', True) and isinstance(mini_edit_cfg.get('drop_time'), (int, float)):
            cutoff = max(0.5, float(mini_edit_cfg['drop_time']) - 0.04)
            visual_cues = [dict(c, end=min(float(c['end']), cutoff)) for c in visual_cues if float(c['start']) < cutoff - 0.05]
        if style=='cinema':
            import textwrap
            visual_cues=[dict(c,text=textwrap.fill(c['text'],width=38,break_long_words=False)) for c in visual_cues]

        # On blended full-screen or hybrid podcast renders of landscape sources, place CutVelo captions
        # in the clean lower ambient zone so they never collide with the centered 16:9 frame.
        fit_caption_y = 0.80 if (is_fit_render and src_w > src_h) else (0.76 if has_wide_shots else None)

        caption_filter = []
        if visual_cues:
            font = font_for_style(style)
            if not font:
                raise ValueError("Caption font is missing. Install fonts-dejavu-core/fonts-liberation or render without captions.")
            shutil.copyfile(font, folder / "caption-font.ttf")
            if low_ram_cloud or is_fit_render or has_wide_shots or width >= 2160:
                # Single libass filter (~12 MB RAM) instead of 60-130 chained drawtext filters (~200-300 MB RAM)
                from caption_styles import build_ass_captions
                ass_text = build_ass_captions(
                    visual_cues,
                    style,
                    width,
                    height,
                    moment=moment,
                    use_split_screen=use_split_screen,
                    y_ratio_override=fit_caption_y,
                )
                (folder / "captions.ass").write_text(ass_text, encoding="utf-8")
                caption_filter.append("subtitles=captions.ass:fontsdir=.")
            else:
                font_cache = {}
                for i, cue in enumerate(visual_cues):
                    (folder / f"caption-{i}.txt").write_text(cue["text"], encoding="utf-8")
                    size=moment.get('caption_size',48)*canvas_scale;color=moment.get('caption_color','white');y=height*moment.get('caption_y',72 if use_split_screen else 58.33)/100
                    appearance=f'fontsize={size}:fontcolor={color}:borderw=3:bordercolor=black:box=1:boxcolor=black@0.45:boxborderw=12:x=(w-text_w)/2:y={y}'
                    dyn_y=f'{height*(0.72 if use_split_screen else 0.68)}-(text_h/2)'
                    if style in DYNAMIC_STYLES:
                        size=min(62,900/max(1,len(cue['text']))/0.64)*canvas_scale
                        border_w=max(2,round(5*canvas_scale))
                        sh_x=max(1,round(3*canvas_scale));sh_y=max(2,round(4*canvas_scale))
                        appearance=f'fontsize={size}:fontcolor=white:borderw={border_w}:bordercolor=black@0.95:shadowcolor=black@0.75:shadowx={sh_x}:shadowy={sh_y}:box=0:x=(w-text_w)/2:y={dyn_y}'
                    preset=preset_appearance(style,cue['text'],width,height)
                    if preset:appearance=preset['filter'];size=preset['size']
                    caption_filter.append(f"drawtext=fontfile=caption-font.ttf:textfile=caption-{i}.txt:expansion=none:{appearance}:enable='gte(t,{cue['start']:.3f})*lt(t,{cue['end']:.3f})'")
                    if style in ACTIVE_HIGHLIGHT_STYLES:
                        from PIL import ImageFont
                        active=cue.get('active_text',cue['text'])
                        (folder/f'caption-active-{i}.txt').write_text(active,encoding='utf-8')
                        pt_size = round(size)
                        face = font_cache.get(pt_size)
                        if face is None:
                            face = ImageFont.truetype(str(font), pt_size)
                            font_cache[pt_size] = face
                        x=width/2-float(face.getlength(cue['text']))/2+float(face.getlength(cue.get('prefix','')))
                        active_y=preset['y'] if preset else dyn_y
                        active_color=preset['active_color'] if preset else '0xFFE600'
                        active_bw=max(2,round(5*canvas_scale)) if not preset else max(1,round(3*canvas_scale))
                        caption_filter.append(f"drawtext=fontfile=caption-font.ttf:textfile=caption-active-{i}.txt:expansion=none:fontsize={size}:fontcolor={active_color}:borderw={active_bw}:bordercolor=black@0.95:shadowcolor=black@0.75:shadowx={max(1,round(3*canvas_scale))}:shadowy={max(2,round(4*canvas_scale))}:box=0:x={x}:y={active_y}:enable='gte(t,{cue['start']:.3f})*lt(t,{cue['end']:.3f})'")
        tail = ","+enhancement_filters(finishing)+(","+",".join(caption_filter) if caption_filter else "")
        music=moment.get('music')
        if music:
            tpath = track_path(source, music, base_dir=folder.parent)
            if not tpath.is_file():raise ValueError('Saved soundtrack file is missing. Upload the song again.')
            (folder/'soundtrack.json').write_text(json.dumps(music,indent=2),encoding='utf-8')
            (folder/'SOUNDTRACK-CREDITS.md').write_text('Uploaded soundtrack: '+music.get('filename','Song')+'\nSource: owner-supplied local upload. Licence: not verified. The owner is responsible for clearing this music for the intended use.\n',encoding='utf-8')
        bank=sound_catalog();events=validate_events(moment.get('sfx',[]),moment['end']-moment['start'],bank,source.get('campaign'))
        if events:
            (folder/'SOUND-CREDITS.json').write_text(json.dumps([{'event':e,'title':bank[e['sound_id']]['title'],'source_url':bank[e['sound_id']]['source_url'],'license':bank[e['sound_id']]['license']} for e in events],indent=2),encoding='utf-8')
        warnings = []
        if silence_note:
            warnings.append(silence_note)
        if edge_text_note:
            warnings.append(edge_text_note)
        if reframe_note:
            warnings.append(reframe_note)
        bw, bh = max(90, (width // 4) // 2 * 2), max(160, (height // 4) // 2 * 2)
        fitted = (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale={bw}:{bh}:force_original_aspect_ratio=increase:flags=bilinear,crop={bw}:{bh},"
            f"gblur=sigma=14,eq=brightness=-0.16:saturation=1.10,scale={width}:{height}:flags=bilinear[blur];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"vignette=PI/6:eval=init[front];"
            f"[blur][front]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
        if width==2160:warnings.append("4K UHD 60fps (2160 × 3840) master export active.")
        if finishing.get("optical_flow"):warnings.append("Optical flow generates intermediate frames; review faces, fast motion and cuts for warping. CPU rendering can be slow.")
        if finishing.get("smart_hdr"):warnings.append("Lifelike HDR color & saturation enhancement applied (skin-safe vibrance + 4K Contrast Adaptive Sharpening).")
        if finishing.get("campaign_skipped"):warnings.append("Optical flow/HDR-style processing skipped because campaign rules restrict visual alterations.")
        if moment.get('music_note'):warnings.append(moment['music_note'])
        if music:warnings.append('Song mixed under original audio. Zoom changes use detected beat positions; review timing and song clearance before posting.')
        if style in DYNAMIC_STYLES and any(c.get('estimated') for c in visual_cues):warnings.append('Word-reveal rhythm is estimated from phrase timings. Review synchronisation; word-timed transcription gives more precise reveals.')
        if plan:
            (folder/'campaign-brief.json').write_text(json.dumps(plan,indent=2),encoding='utf-8')
            warnings.append('Campaign rules attached. Topic matches are lexical; manually check footage, logos, disclosures and all other instructions.')
        if with_captions and any(c["start"] < boundary < c["end"] for c in source.get("cues",[]) for boundary in (moment["start"],moment["end"])):
            warnings.append("A cut crosses a subtitle cue. Check opening/closing caption wording against the audio.")
        voyager = shutil.which("voyager")
        if voyager and source["info"]["audio"]:
            original_audio = folder / "original-cut.wav"
            run(["ffmpeg","-hide_banner","-loglevel","error","-nostdin","-y","-ss",str(moment["start"]),"-i",source["video"],"-t",str(moment["end"]-moment["start"]),"-vn","-c:a","pcm_s16le",str(original_audio)],timeout=90)
        zooms=moment.get('zoom_cuts',[]) if (zoom_allowed(plan) and not use_split_screen and not has_wide_shots) else []
        if zooms:
            (folder/'zoom-cuts.json').write_text(json.dumps(zooms,indent=2),encoding='utf-8')
            warnings.append('Crop version uses 10% punch-ins. Check faces, text and logos near the frame edge. Full-frame version stays unzoomed.')
        if moment.get('zoom_note'):warnings.append(moment['zoom_note'])
        if moment.get('zoom_blocked'):warnings.append('Zoom cuts automatically skipped. '+moment.get('zoom_block_reason','Campaign framing directions prohibit them.'))
        overlay_filter = ""
        if plan and plan.get('id'):
            assets_dir = Path(folder).parents[2] / 'campaign-assets' / plan['id']
            overlays = sorted(assets_dir.glob('*.png')) if assets_dir.is_dir() else []
            if overlays:
                shutil.copyfile(overlays[0], folder / 'campaign-overlay.png')
                ov_w = round(width * (0.34 if use_split_screen else 0.38))
                ov_y = 'H*0.032' if use_split_screen else 'H*0.08'
                overlay_filter = f"[pre_ov];movie=campaign-overlay.png,scale={ov_w}:-1[ov];[pre_ov][ov]overlay=(W-w)/2:{ov_y}"
                warnings.append(f"Campaign overlay applied ({overlays[0].name}) throughout entire clip.")

        hook_banner_filter = ""
        crop_base = crop_graph(crop, zooms, width, height)
        split_seam_y = None
        if use_split_screen and facecam:
            from streamer_cover import split_screen_filter
            crop_base, split_seam_y = split_screen_filter(src_w, src_h, facecam, width=width, height=height)
            warnings.append(f"Streamer split-screen framing applied ({facecam.get('corner', 'facecam')} on top + gameplay below).")
        rules_blob = '\n'.join((plan or {}).get('rules', []))
        no_extra_text = bool(re.search(r"\b(?:no|without|do not add) (?:text|overlays|graphics|filters)\b", rules_blob, re.I))
        if moment.get('hook_banner', True) is not False and not no_extra_text and not (mini_edit_cfg and mini_edit_cfg.get('pure_no_captions')):
            try:
                from streamer_cover import render_hook_banner_png
                from title_suggestions import best_title, short_video_hook
                _junk_hook_re = re.compile(
                    r"^(?:"
                    r"(?:frameio|frame\.?io|youtube|youtu\.?be|yt|tiktok|tt|instagram|insta|ig|reel|twitch|kick|gdrive|drive|dropbox|vimeo|twitter|x|imported|campaign|direct|local|studio|source|video|clip|download|upload|untitled|media|file|asset|master)(?:[-_\s]+[a-z0-9_.-]+)*"
                    r"|selected\s+moment"
                    r"|(?:img|vid|mov|dsc|pxl|dcim|rpreplay|screenrecording|screen[-_\s]*recording|screenshot|trim|output|export)[-_\s0-9a-z]*"
                    r"|[a-f0-9]{16,}"
                    r")$",
                    re.I,
                )
                _src_stem_clean = re.sub(r"\.(?:mp4|mov|mkv|webm|m4v)$", "", str(source.get('filename', '') or '').strip(), flags=re.I).strip().lower()
                def _is_junk_hook(txt: str) -> bool:
                    raw = str(txt or "").strip()
                    clean = re.sub(r"\.(?:mp4|mov|mkv|webm|m4v)$", "", raw, flags=re.I).strip()
                    low = clean.lower()
                    if not clean or len(clean) < 4:
                        return True
                    if re.search(r"(?:https?://|www\.|\.(?:com|io|be|net|org|mp4|mov|mkv|webm)\b)", low):
                        return True
                    if any(tok in low for tok in ("frameio", "frame.io", "imported-source", "campaign-source", "dropbox-source", "gdrive-", "youtube-", "tiktok-", "instagram-", "ig-reel", "twitch-", "kick-")):
                        return True
                    if _junk_hook_re.match(clean):
                        return True
                    # If the hook is literally an unspaced slug matching the filename (e.g. "yt_abc123_0-00_to_1-00"), reject it
                    if _src_stem_clean and low == _src_stem_clean and " " not in clean and ("-" in clean or "_" in clean):
                        return True
                    return False

                from story_moments import sanitize_on_screen_hook, is_banned_ai_filler
                explicit_hook = str(moment.get('on_screen_hook') or moment.get('hook_banner_text') or moment.get('hook') or '').strip()
                if explicit_hook and not _is_junk_hook(explicit_hook) and not is_banned_ai_filler(explicit_hook):
                    banner_text = sanitize_on_screen_hook(explicit_hook, max_words=6) or short_video_hook(explicit_hook)
                else:
                    safe_fn = '' if _is_junk_hook(source.get('filename', '')) else source.get('filename', '')
                    pseudo_clip = {
                        'filename': safe_fn,
                        'metadata': {'youtube_title': '', 'description': ''},
                        'studio_provenance': {'campaign': plan or {}},
                    }
                    rec_title, _, _ = best_title(pseudo_clip, cues)
                    banner_text = '' if (_is_junk_hook(rec_title) or is_banned_ai_filler(rec_title)) else (sanitize_on_screen_hook(rec_title, max_words=6) or short_video_hook(rec_title))
                # Strip any non-ASCII glyphs/emojis so Linux fonts never render missing-glyph boxes
                banner_text = re.sub(r"[^\x20-\x7E]", "", str(banner_text or "")).strip()
                if _is_junk_hook(banner_text) or is_banned_ai_filler(banner_text):
                    banner_text = ""
                banner_info = render_hook_banner_png(banner_text, folder / 'hook-banner.png', width=width) if banner_text else None
                if banner_info:
                    if split_seam_y is not None:
                        banner_y = max(round(height * 0.25), split_seam_y - banner_info['height'] // 2)
                    else:
                        # TikTok-safe top zone (y=280 on 1920h): cleanly below top tabs and above wide-action window
                        banner_y = round(height * 0.146)
                    clip_dur = max(0.5, float(moment['end']) - float(moment['start']))
                    hook_dur = float(moment.get('hook_banner_duration', 2.9))
                    if not moment.get('hook_banner_persist') and clip_dur > hook_dur + 1.2:
                        if low_ram_cloud:
                            hook_banner_filter = (
                                f"[pre_hb];movie=hook-banner.png[hb];"
                                f"[pre_hb][hb]overlay=(W-w)/2:{banner_y}:enable='lte(t,{hook_dur:.2f})'"
                            )
                        else:
                            fade_st = max(0.8, hook_dur - 0.30)
                            hook_banner_filter = (
                                f"[pre_hb];movie=hook-banner.png,loop=-1:size=1,setpts=N/({req_fps}*TB),format=rgba,"
                                f"fade=t=out:st={fade_st:.2f}:d=0.30:alpha=1[hb];"
                                f"[pre_hb][hb]overlay=(W-w)/2:{banner_y}:shortest=1:enable='lte(t,{hook_dur + 0.05:.2f})'"
                            )
                    else:
                        hook_banner_filter = f"[pre_hb];movie=hook-banner.png[hb];[pre_hb][hb]overlay=(W-w)/2:{banner_y}"
            except Exception:
                hook_banner_filter = ""

        variants=(("crop", crop_base+tail+hook_banner_filter+overlay_filter+"[out]"), ("fit", fitted+tail+hook_banner_filter+overlay_filter+"[out]"))
        if plan and plan.get('layout')=='fit':variants=variants[1:]
        if not moment.get('render_variant') and low_ram_cloud and len(variants) > 1:
            moment['render_variant'] = 'crop'
        if moment.get('render_variant'):variants=tuple((name,graph) for name,graph in variants if name==moment['render_variant'])
        orig_moment['render_variant'] = moment.get('render_variant')
        orig_moment['rendered_variants'] = [name for name, _ in variants]
        cloud = low_ram_cloud
        for variant, graph in variants:
            if events or music:graph+=';'+audio_graph(events,moment['end']-moment['start'],source['info']['audio'],music)
            graph_file = folder / f"{variant}-filter.txt"
            graph_file.write_text(graph, encoding="utf-8")
            encoder, encoder_extra = detect_video_encoder()
            if width >= 2160 and not cloud:
                # Windows Media Foundation (h264_mf) often rejects 3840px vertical height; use fast high-quality libx264 for 4K.
                if encoder == "h264_mf":
                    encoder, encoder_extra = ("libx264", ["-preset", "fast", "-crf", "17", "-profile:v", "high"])
                elif encoder == "libx264":
                    encoder_extra = ["-preset", "fast", "-crf", "17", "-profile:v", "high"]
            threads = _render_threads()
            def build_command(codec, extra, fps_override=None):
                eff_extra = list(extra)
                if codec == "libx264":
                    if cloud:
                        eff_extra = ["-preset", "ultrafast", "-crf", "22", "-profile:v", "high", "-x264-params", "rc-lookahead=0:sync-lookahead=0:bframes=0:ref=1:threads=1:me=dia:subme=1"]
                    maxrate = "6M" if cloud else quality['video_bitrate']
                    bufsize = "10M" if cloud else quality['video_bitrate']
                    rate_args = ["-maxrate", maxrate, "-bufsize", bufsize]
                else:
                    rate_args = ["-b:v", quality['video_bitrate'], "-maxrate", quality['video_bitrate'], "-bufsize", quality['video_bitrate']]
                in_threads = ["-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1"] if cloud else []
                mux_cap = ["-max_muxing_queue_size", "128"] if cloud else []
                fr = str(fps_override or quality['frame_rate'])
                from media_tools import filter_complex_script_flag
                fc_flag = filter_complex_script_flag()
                cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *in_threads, "-ss", str(moment["start"]), "-i", source["video"], "-t", str(moment["end"]-moment["start"]),
                       fc_flag, graph_file.name, "-map", "[out]", "-map", "0:a:0?", "-c:v", codec, *eff_extra, *rate_args, "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-r", fr, "-c:a", "aac", "-b:a", quality['audio_bitrate'], "-ar", "48000", "-movflags", "+faststart", *mux_cap, "-threads", threads]
                if source["info"]["audio"]:
                    cmd += ["-af", "alimiter=limit=0.89:level=false"]
                if events or music:
                    # Insert additional inputs before filter options; exact file paths come only from the catalog.
                    insert=cmd.index(fc_flag);inputs=[]
                    for e in events:inputs+=['-i',bank[e['sound_id']]['path']]
                    if music:inputs+=['-i',str(track_path(source,music,base_dir=folder.parent))]
                    cmd[insert:insert]=inputs
                    mapping=cmd.index('0:a:0?');cmd[mapping]='[audioout]'
                    if '-af' in cmd:
                        n=cmd.index('-af');del cmd[n:n+2]
                    n=cmd.index('-t');del cmd[n:n+2]
                    cmd+=['-t',str(moment['end']-moment['start'])]
                return cmd
            render_timeout = 900 if (cloud or width >= 2160) else 600
            try:
                from streamer_cover import release_memory
                release_memory()
            except Exception:
                pass
            try:
                run(build_command(encoder, encoder_extra)+[f"{variant}.mp4"], cwd=folder, timeout=render_timeout)
            except ValueError:
                if cloud and int(quality['frame_rate']) > 30:
                    run(build_command(encoder, encoder_extra, fps_override="30")+[f"{variant}.mp4"], cwd=folder, timeout=render_timeout)
                    warnings.append(f"{variant}: fell back to 30fps on cloud render.")
                elif not cloud:
                    fb_codec, fb_extra = ("libx264", ["-preset", "fast", "-crf", "18", "-profile:v", "high"])
                    if encoder != fb_codec or encoder_extra != fb_extra:
                        run(build_command(fb_codec, fb_extra)+[f"{variant}.mp4"], cwd=folder, timeout=render_timeout)
                    else:
                        raise
                else:
                    raise
            info = probe(folder / f"{variant}.mp4")
            dur_tol = 1.0 if trimmed_path else 0.5
            if abs(info["duration"] - (moment["end"]-moment["start"])) > dur_tol:
                raise ValueError("Export duration did not match the selected cut.")
            if mini_edit_cfg:
                if float(info.get("duration") or 0.0) < 3.6:
                    warnings.append(f"{variant}: Mini-Edit skipped (rendered clip is under 3.6s after trimming).")
                else:
                    from mini_edit import apply_mini_edit_to_file
                    variant_mp4 = folder / f"{variant}.mp4"
                    pre_backup = folder / f"{variant}-pre-miniedit.mp4"
                    shutil.copy2(variant_mp4, pre_backup)
                    data_root = folder.parents[2]
                    eff_drop = mini_edit_cfg.get('drop_time')
                    if eff_drop is not None and str(eff_drop).strip() != '':
                        try:
                            max_drop = max(1.0, round(float(info["duration"]) - 1.6, 2))
                            eff_drop = round(max(1.0, min(float(eff_drop), max_drop)), 2)
                        except (TypeError, ValueError):
                            eff_drop = None
                    me_meta, _ = apply_mini_edit_to_file(
                        src_video=pre_backup,
                        out_video=variant_mp4,
                        data_dir=data_root,
                        style=mini_edit_cfg.get('style', 'beat_drop'),
                        transition_preset=mini_edit_cfg.get('transition_preset', 'auto'),
                        drop_time=eff_drop,
                        track_id=mini_edit_cfg.get('track_id'),
                        song_drop_sec=mini_edit_cfg.get('song_drop_sec'),
                        song_mode=mini_edit_cfg.get('song_mode', 'buildup'),
                        edit_music_volume=mini_edit_cfg.get('edit_music_volume', 85),
                        edit_clip_volume=mini_edit_cfg.get('edit_clip_volume', 35),
                        hook_music_volume=mini_edit_cfg.get('hook_music_volume'),
                        isolate_vocals=mini_edit_cfg.get('isolate_vocals'),
                        hook_caption=mini_edit_cfg.get('hook_caption', ''),
                        hook_caption_duration=mini_edit_cfg.get('hook_caption_duration'),
                        impact_text=mini_edit_cfg.get('impact_text', ''),
                        cues=source.get('cues'),
                        clip_start=moment['start'],
                        clip_end=moment['end'],
                        source_clip_start=orig_moment['start'],
                        source_clip_end=orig_moment['end'],
                        full_source_video=orig_source.get('video'),
                    )
                    moment['mini_edit_result'] = me_meta
                    orig_moment['mini_edit_result'] = me_meta
                    mode_tag = "full-video montage" if me_meta.get("montage_mode") == "full_video" else "highlight cuts"
                    warnings.append(f"{variant}: Hook -> {me_meta['style_name']} Mini-Edit applied at {me_meta['drop_time']:.1f}s ({me_meta['beat_cuts']} beat hits, {mode_tag}).")
            raw_co = moment.get('cold_open')
            co_explicitly_on = isinstance(raw_co, dict) and raw_co.get('enabled') is True
            co_explicitly_off = (raw_co is False) or (isinstance(raw_co, dict) and raw_co.get('enabled') is False)
            clip_dur_now = float(probe(folder / f"{variant}.mp4").get("duration") or 0.0)
            pure_clean = bool(mini_edit_cfg and mini_edit_cfg.get('pure_no_captions'))
            if not co_explicitly_off and not pure_clean and (not mini_edit_cfg or co_explicitly_on) and clip_dur_now >= 8.5:
                try:
                    from cold_open import apply_cold_open_to_file
                    from sound_effects import forbidden as sfx_forbidden
                    co_cfg = raw_co if isinstance(raw_co, dict) else {}
                    variant_mp4 = folder / f"{variant}.mp4"
                    pre_co = folder / f"{variant}-pre-coldopen.mp4"
                    shutil.copy2(variant_mp4, pre_co)
                    data_root = folder.parents[2]
                    from story_moments import sanitize_on_screen_hook
                    raw_teaser = "" if no_extra_text else str(co_cfg.get('teaser_text') or moment.get('on_screen_hook') or moment.get('hook') or '').strip()
                    teaser_txt = "" if no_extra_text else sanitize_on_screen_hook(raw_teaser, max_words=6)
                    sfx_kind = "none" if sfx_forbidden(plan) else str(co_cfg.get('sfx_style') or 'whoosh_snap')
                    co_meta, _ = apply_cold_open_to_file(
                        src_video=pre_co,
                        out_video=variant_mp4,
                        cold_open_start=co_cfg.get('cold_open_start'),
                        cold_open_end=co_cfg.get('cold_open_end'),
                        teaser_text=teaser_txt,
                        sfx_style=sfx_kind,
                        data_dir=data_root,
                    )
                    pre_co.unlink(missing_ok=True)
                    moment['cold_open_result'] = co_meta
                    orig_moment['cold_open_result'] = co_meta
                    warnings.append(f"{variant}: Auto Climax Cold-Open Flash ({co_meta['cold_open_duration']:.1f}s + {co_meta['sfx_style']}) baked into 0.0s.")
                except Exception as exc:
                    warnings.append(f"{variant}: Auto Climax Cold-Open skipped ({str(exc)[:100]}).")
            # Measured QC stays beside the export; do not label this an editorial review.
            if voyager:
                try:
                    review_command = [voyager,"media","review",str(folder/f"{variant}.mp4"),"--output",str(folder/f"{variant}-qc"),"--json"]
                    if original_audio:
                        review_command += ["--audio-source",str(original_audio)]
                    review = run(review_command,timeout=120)
                    (folder/f"{variant}-review.json").write_text(review,encoding="utf-8")
                    report = json.loads(review).get("result",{})
                    if report.get("passed") is False:
                        warnings.append(f"{variant}: media checks flagged an issue; review before posting.")
                    audio = report.get("audio") or {}
                    if isinstance(audio.get("truePeakDBTP"),(float,int)) and audio["truePeakDBTP"] > -1:
                        warnings.append(f"{variant}: true peak is above -1 dBTP; check the audio.")
                    if isinstance(audio.get("integratedLUFS"),(float,int)) and not -18 <= audio["integratedLUFS"] <= -10:
                        warnings.append(f"{variant}: audio is {audio['integratedLUFS']:.1f} LUFS; source level was preserved. Listen before posting.")
                except (ValueError, subprocess.TimeoutExpired):
                    warnings.append(f"{variant}: automatic media review unavailable; check picture and sound before posting.")
            else:
                warnings.append(f"{variant}: Voyager media review is not installed.")
        if not cues:
            warnings.append("No burned captions: add a transcript and render again for captions.")
        return warnings
    finally:
        if original_audio and original_audio.is_file():
            original_audio.unlink(missing_ok=True)
        if trimmed_path and trimmed_path.is_file():
            trimmed_path.unlink(missing_ok=True)


def install_studio(app, store, data, import_export, vault=None):
    root = data / "studio"; root.mkdir(exist_ok=True)
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clip-studio")
    app.config["STUDIO_POOL"] = executor
    lock = threading.RLock()
    active_renders={}
    engagement = Engagement(store)

    def lab_selection(body):
        platform=body.get('platform','youtube')
        try:window=int(body.get('window_hours',24))
        except (TypeError,ValueError):raise ValueError('Choose an observation window.') from None
        if platform not in ('youtube','instagram') or window not in (24,72,168):
            raise ValueError('Choose YouTube or Instagram and a 24-hour, 72-hour or 7-day window.')
        return platform,window

    @app.get('/api/studio/engagement')
    def engagement_status():
        platform,window=lab_selection(request.args)
        return jsonify(engagement.status(platform,window))

    @app.post('/api/studio/engagement/train')
    def engagement_train():
        platform,window=lab_selection(request.get_json(silent=True) or {})
        engagement.train(platform,window)
        return jsonify(engagement.status(platform,window))
    with store.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS studio (id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    def _current_uid():
        try:
            ua = app.extensions.get("user_auth") or {}
            u = ua.get("resolve_current_user", lambda: None)()
            return str(u["id"]) if (u and u.get("id")) else ""
        except RuntimeError:
            return ""

    def save(source):
        if isinstance(source, dict) and not source.get("owner_user_id"):
            uid = _current_uid()
            if uid:
                source["owner_user_id"] = uid
        with store.connect() as db:
            db.execute("INSERT OR REPLACE INTO studio VALUES (?,?)", (source["id"],json.dumps(source)))

    def all_sources():
        with store.connect() as db:
            return [json.loads(r["body"]) for r in db.execute("SELECT body FROM studio ORDER BY rowid DESC")]

    def visible_sources():
        uid = _current_uid()
        items = all_sources()
        if uid:
            return [s for s in items if str(s.get("owner_user_id") or "") == uid]
        return items

    def _delete_user_studio_sources(uid: str):
        if not uid:
            return
        with lock:
            for s in all_sources():
                if str(s.get("owner_user_id") or "") == uid:
                    with store.connect() as db:
                        db.execute("DELETE FROM studio WHERE id=?", (s["id"],))
                    shutil.rmtree(root / s["id"], ignore_errors=True)

    app.extensions["delete_user_studio_sources"] = _delete_user_studio_sources

    def get(id):
        with store.connect() as db:
            row = db.execute("SELECT body FROM studio WHERE id=?",(id,)).fetchone()
        if not row: abort(404)
        src = json.loads(row["body"])
        uid = _current_uid()
        if uid and str(src.get("owner_user_id") or "") != uid:
            abort(404)
        return src

    def public(source):
        result={k:v for k,v in source.items() if k not in ("video","cues","moment_history","removed_rejected_moments","audio_energy")}
        reason=zoom_block_reason(source.get('campaign'))
        result['library_moment_ids']=list(dict.fromkeys(e['moment']['id'] for e in source.get('exports',[]) if e.get('review_archived_at')))
        result['zoom_policy']=zoom_policy(source)
        result['music_policy']={'allowed':not bool(music_block_reason(source.get('campaign'))),'reason':music_block_reason(source.get('campaign'))}
        return result

    def require_idle(source):
        if source["state"] in ("downloading","inspecting","transcribing","rendering","cancelling","analysing_music","automatic"):
            raise ValueError("Wait for the current Clip Studio task to finish.")

    # Nothing external is retried on restart. Keep completed exports and feedback.
    for source in all_sources():
        if source["state"] in ("downloading","inspecting","transcribing","rendering","cancelling","analysing_music","automatic"):
            if source.get('automatic_job'):source['automatic_job'].update(state='interrupted',phase='CutVelo closed during generation. Completed drafts remain available; start a new batch for unfinished work.')
            source.update(state="interrupted", error="CutVelo closed during this task. Retry inspection, transcription or rendering; existing files remain.")
            for export in source.get("exports",[]):
                if export["state"] in ('rendering','cancelling'): export["state"] = "interrupted"
            lpr = source.get("last_prompt_run")
            if isinstance(lpr, dict) and "rendered_count" not in lpr:
                ids = set(lpr.get("export_ids") or [])
                done = [e for e in source.get("exports", []) if e.get("id") in ids and e.get("state") == "ready"]
                lpr["rendered_count"] = len(done)
                lpr["interrupted"] = True
                lpr["sent_clip_ids"] = [e["sent_clip_id"] for e in done if e.get("sent_clip_id")]
            save(source)

    def task(id, action):
        try:
            action()
        except Exception as exc:
            with lock:
                source = get(id)
                source.update(state="error", error=str(exc)[:1500] if isinstance(exc,(ValueError,subprocess.TimeoutExpired)) else "Local processing failed. You can retry; the original is preserved.")
                for export in source.get("exports",[]):
                    if export["state"] == "rendering":
                        export["state"]="error";export['error']=source['error']
                save(source)

    def inspect(id):
        source=get(id); info=inspect_source(source["video"])
        energy=None
        v_size = Path(source["video"]).stat().st_size if Path(source["video"]).is_file() else 0
        skip_energy = _is_low_ram_cloud() and (float(info.get("duration") or 0) > 900.0 or v_size > 350 * 1024 * 1024)
        if info.get("audio") and not skip_energy:
            from audio_energy import analyze_audio_energy
            energy=analyze_audio_energy(source["video"])
        with lock:
            source=get(id);source.update(info=info,audio_energy=energy,state="ready",error="",progress_pct=100,progress_stage="Ready");save(source)

    @app.get("/api/studio")
    def studio_state():
        from local_transcription import transcription_available
        from groq_ai import get_ai_settings
        ai_st = get_ai_settings(vault) if vault else {}
        return jsonify(
            sources=[public(s) for s in visible_sources()],
            local_transcription=bool(transcription_available(shutil.which("voyager")) or (ai_st.get("groq_configured") and ai_st.get("groq_whisper_enabled"))),
            groq_whisper=bool(ai_st.get("groq_configured") and ai_st.get("groq_whisper_enabled")),
            squidswift_available=bool(squidswift_executable()),
        )

    @app.get("/api/studio/jobs")
    def studio_jobs():
        jobs = []
        stage_defaults = {
            "downloading": (12, "Downloading video..."),
            "inspecting": (15, "Inspecting video..."),
            "transcribing": (35, "Transcribing audio..."),
            "analysing_music": (45, "Detecting song beats..."),
            "automatic": (30, "Generating automatic clips..."),
        }
        for s in visible_sources():
            st = (s.get("state") or "").lower()
            if st in stage_defaults:
                def_pct, def_stage = stage_defaults[st]
                stage_text = s.get("progress_stage") or def_stage
                if st == "automatic" and isinstance(s.get("automatic_job"), dict):
                    stage_text = s["automatic_job"].get("phase") or stage_text
                jobs.append({
                    "kind": st,
                    "source_id": s["id"],
                    "export_id": "",
                    "title": s.get("filename") or "Studio video",
                    "progress_pct": int(s.get("progress_pct") or def_pct),
                    "progress_stage": stage_text,
                })
            for ex in (s.get("exports") or []):
                if (ex.get("state") or "").lower() == "rendering":
                    jobs.append({
                        "kind": "beat_sync" if ex.get("beat_sync") else "render",
                        "source_id": s["id"],
                        "export_id": ex["id"],
                        "title": (ex.get("moment") or {}).get("hook") or (ex.get("moment") or {}).get("title") or s.get("filename") or "Rendering Short",
                        "progress_pct": int(ex.get("progress_pct") or 18),
                        "progress_stage": ex.get("progress_stage") or "Rendering vertical Short...",
                    })
        return jsonify(jobs=jobs)

    @app.get('/api/studio/campaigns/<campaign_id>')
    def studio_campaign_preview(campaign_id):
        return jsonify(campaign_plan(app.config['CAMPAIGNS'],campaign_id))

    campaign_source_cache = {}

    def _campaign_sources_for(campaign_id, force=False):
        plan = campaign_plan(app.config['CAMPAIGNS'], campaign_id)
        key = (campaign_id, plan.get('rules_hash', ''))
        cached = campaign_source_cache.get(key)
        if cached and not force and time.time() - cached[0] < 300:
            return plan, cached[1]
        from campaign_sources import discover_campaign_sources
        items = discover_campaign_sources(plan)
        campaign_source_cache[key] = (time.time(), items)
        return plan, items

    @app.get('/api/studio/campaigns/<campaign_id>/sources')
    def studio_campaign_sources(campaign_id):
        force = request.args.get('refresh') == '1'
        _, items = _campaign_sources_for(campaign_id, force=force)
        return jsonify(ok=True, sources=items)

    @app.post('/api/studio/campaigns/<campaign_id>/fetch-source')
    def fetch_campaign_source(campaign_id):
        body = request.get_json(silent=True) or {}
        source_id = str(body.get('source_id', '')).strip()
        if not source_id:
            raise ValueError('Choose a campaign video to import.')
        plan, items = _campaign_sources_for(campaign_id)
        item = next((x for x in items if x['id'] == source_id), None)
        if not item:
            raise ValueError('That video was not found in the current campaign links. Refresh the list and try again.')
        if not item.get('downloadable'):
            raise ValueError(item.get('note') or 'This source cannot be downloaded automatically.')
        if shutil.disk_usage(data).free < EXPORT_RESERVE_BYTES:
            raise ValueError('Free at least 250 MB before downloading a campaign video.')
        cid = uuid.uuid4().hex
        folder = root / cid
        folder.mkdir()
        path = folder / 'source.mp4'
        auto_find = bool(body.get('auto_find'))
        with lock:
            source = {
                'id': cid,
                'filename': item.get('filename') or 'campaign-source.mp4',
                'video': str(path),
                'hash': 'pending-' + cid,
                'state': 'downloading',
                'progress_pct': 10,
                'progress_stage': 'Downloading campaign video...',
                'error': '',
                'moments': [],
                'exports': [],
                'cues': [],
                'transcript_count': 0,
                'campaign': plan,
                'editing_approach': 'campaign' if plan.get('rules_complete') else 'tight',
                'auto_find': auto_find,
                'campaign_source_url': item.get('url'),
                'created_at': datetime.now(timezone.utc).isoformat(),
            }
            save(source)

        def download_and_prepare():
            from campaign_sources import download_campaign_source
            download_campaign_source(item, path, max_bytes=SOURCE_UPLOAD_BYTES)
            digest = _fast_file_hash(path)
            with lock:
                latest = get(cid)
                if any(s.get('id') != cid and s.get('hash') == digest for s in all_sources()):
                    path.unlink(missing_ok=True)
                    raise ValueError('This campaign video is already in Clip Studio.')
                latest.update(hash=digest, state='inspecting', progress_pct=45, progress_stage='Inspecting downloaded video...')
                save(latest)
            inspect(cid)
            if auto_find and get(cid).get('info', {}).get('audio'):
                with lock:
                    latest = get(cid)
                    latest.update(state='transcribing', progress_pct=55, progress_stage='Transcribing audio...')
                    save(latest)
                transcribe_work(cid)

        executor.submit(task, cid, download_and_prepare)
        return jsonify(ok=True, id=cid), 202

    @app.post('/api/studio/<id>/music')
    def upload_music(id):
        with lock:
            source=get(id);require_idle(source)
            file=request.files.get('music')
            if not file:
                body=request.get_json(silent=True) or {}
                if body.get('detach'):source.pop('music',None)
                elif source.get('music'):source['music']=music_settings(source['music'],body)
                else:raise ValueError('Upload a song first.')
                save(source);return jsonify(ok=True)
            if Path(file.filename or '').suffix.lower() not in ('.mp3','.wav','.m4a','.aac','.ogg','.flac'):
                raise ValueError('Choose an MP3, WAV, M4A, AAC, OGG or FLAC song (up to 100 MB and 10 minutes).')
            file.stream.seek(0,2);size=file.stream.tell();file.stream.seek(0)
            if not 0<size<=100*1024**2:raise ValueError('Song must be between 1 byte and 100 MB.')
            if shutil.disk_usage(data).free<size+256*1024**2:raise ValueError('Free more disk space before uploading music.')
            token=uuid.uuid4().hex;folder=root/id/('music-'+token);folder.mkdir()
            path=folder/'track.audio';file.save(path)
            source.update(state='analysing_music',error='');save(source)
        def analyse():
            decoded = folder / 'analysis.wav'
            try:
                raw=json.loads(run(['ffprobe','-v','error','-show_format','-show_streams','-of','json',str(path)],timeout=45))
                info={'duration':float(raw.get('format',{}).get('duration',0)),'audio':any(x.get('codec_type')=='audio' for x in raw.get('streams',[]))}
                if not info.get('audio') or not 3<=info['duration']<=600:raise ValueError('Song must contain audio and be 3 seconds to 10 minutes long.')
                run(['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-y','-i',str(path),'-vn','-ac','1','-ar','11025','-c:a','pcm_s16le',str(decoded)],timeout=90)
                with wave.open(str(decoded),'rb') as w:samples=np.frombuffer(w.readframes(w.getnframes()),dtype='<i2').astype(float)/32768
                detected=detect_beats(samples)
                track=dict(id=token,filename=Path(file.filename).name,duration=info['duration'],offset=0,gain_db=-18,**detected)
                (folder/'beats.json').write_text(json.dumps(track,indent=2),encoding='utf-8')
                decoded.unlink(missing_ok=True)
                with lock:
                    latest=get(id);latest.update(music=track,state='ready',error='');save(latest)
            except Exception:
                shutil.rmtree(folder, ignore_errors=True)
                raise
        executor.submit(task,id,analyse)
        return jsonify(ok=True,state='analysing_music')

    @app.get('/api/studio/<id>/music/audio')
    def music_audio(id):
        source=get(id)
        if not source.get('music'):abort(404)
        return send_file(track_path(source,source['music'],base_dir=root/id),mimetype={'.mp3':'audio/mpeg','.wav':'audio/wav','.m4a':'audio/mp4','.aac':'audio/aac','.ogg':'audio/ogg','.flac':'audio/flac'}.get(Path(source['music']['filename']).suffix.lower(),'audio/mpeg'),download_name=source['music']['filename'],conditional=True)

    def _safe_campaign_plan(campaign_id):
        if not campaign_id:
            return None
        try:
            return campaign_plan(app.config['CAMPAIGNS'], campaign_id)
        except Exception:
            return None

    @app.post("/api/studio/sources")
    def upload_source():
        campaign_id=request.form.get('campaign_id','')
        plan=_safe_campaign_plan(campaign_id)
        file=request.files.get("video")
        ext = Path(file.filename or "").suffix.lower() if file else ""
        if not file or not file.filename or ext not in (".mp4", ".mov", ".m4v"):
            raise ValueError("Choose an MP4 or MOV source video (up to 10 GB). Landscape and long videos are supported.")
        file.stream.seek(0,2)
        size=file.stream.tell()
        file.stream.seek(0)
        check_source_size(size)
        if shutil.disk_usage(data).free < size + EXPORT_RESERVE_BYTES:
            raise ValueError("Not enough disk space: leave room for the saved source plus at least 250 MB for exports.")
        id=uuid.uuid4().hex; folder=root/id;folder.mkdir()
        path=folder/f"source{ext}";file.save(path)
        with path.open("rb") as handle:
            digest=hashlib.file_digest(handle,"sha256").hexdigest()
        with lock:
            if any(s.get("hash")==digest for s in all_sources()):
                path.unlink();folder.rmdir();raise ValueError("This source is already in Clip Studio.")
            source={"id":id,"filename":Path(file.filename).name,"video":str(path),"hash":digest,"state":"inspecting","error":"","moments":[],"exports":[],"cues":[],"transcript_count":0,"created_at":datetime.now(timezone.utc).isoformat()}
            if plan:source['campaign']=plan
            source['auto_find']=bool(plan and request.form.get('auto_find')=='on')
            save(source)
        def prepare_source():
            inspect(id)
            if source['auto_find'] and get(id).get('info',{}).get('audio'):
                with lock:
                    latest=get(id);latest.update(state='transcribing');save(latest)
                transcribe_work(id)
        executor.submit(task,id,prepare_source)
        return jsonify(id=id),202

    @app.post("/api/studio/sources/stream")
    def upload_source_stream():
        """Zero-RAM 1 MB chunked binary upload for 2-10GB 4K MP4/MOV source videos."""
        raw_name = request.headers.get("X-Filename") or request.args.get("filename") or f"source-{uuid.uuid4().hex[:8]}.mp4"
        campaign_id = request.headers.get("X-Campaign-Id") or request.args.get("campaign_id") or ""
        auto_find_raw = str(request.headers.get("X-Auto-Find") or request.args.get("auto_find") or "").strip().lower()
        auto_find = auto_find_raw in ("1", "true", "yes", "on")
        plan = _safe_campaign_plan(campaign_id)
        ext = Path(raw_name).suffix.lower()
        if ext not in (".mp4", ".mov", ".m4v"):
            ext = ".mp4"
        id = uuid.uuid4().hex
        folder = root / id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"source{ext}"
        h = hashlib.sha256()
        total = 0
        try:
            with path.open("wb") as out_fp:
                while True:
                    chunk = request.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    out_fp.write(chunk)
                    h.update(chunk)
                    total += len(chunk)
            check_source_size(total)
            digest = h.hexdigest()
            with lock:
                if any(s.get("hash") == digest for s in all_sources()):
                    shutil.rmtree(folder, ignore_errors=True)
                    raise ValueError("This source is already in Clip Studio.")
                source = {
                    "id": id,
                    "filename": Path(raw_name).name,
                    "video": str(path),
                    "hash": digest,
                    "state": "inspecting",
                    "progress_pct": 10,
                    "progress_stage": "Inspecting streamed video...",
                    "error": "",
                    "moments": [],
                    "exports": [],
                    "cues": [],
                    "transcript_count": 0,
                    "auto_find": auto_find,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                if plan:
                    source["campaign"] = plan
                save(source)

            def prepare_streamed():
                inspect(id)
                if auto_find:
                    auto_find_and_keep_work(id)

            executor.submit(task, id, prepare_streamed)
            return jsonify(id=id, bytes=total), 202
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    chunked_root = root / ".chunked"
    chunk_locks: dict[str, threading.Lock] = {}
    chunk_locks_guard = threading.Lock()
    CHUNK_DEFAULT_BYTES = 16 * 1024 * 1024
    CHUNK_MIN_BYTES = 1024 * 1024
    CHUNK_MAX_BYTES = 32 * 1024 * 1024

    def _chunk_dir(upload_id: str) -> Path:
        uid = re.sub(r"[^a-f0-9]", "", str(upload_id or "").lower())
        if len(uid) < 16:
            raise ValueError("Invalid chunked upload ID.")
        return chunked_root / uid

    def _chunk_lock(upload_id: str) -> threading.Lock:
        with chunk_locks_guard:
            lk = chunk_locks.get(upload_id)
            if lk is None:
                lk = threading.Lock()
                chunk_locks[upload_id] = lk
            return lk

    @app.post("/api/studio/sources/chunked/init")
    def init_chunked_source_upload():
        """Initialize a resumable chunked upload for large 4K/MOV source videos."""
        body = request.get_json(silent=True) or {}
        raw_name = str(body.get("filename") or f"source-{uuid.uuid4().hex[:8]}.mp4").strip()
        total_bytes = int(body.get("total_bytes") or 0)
        campaign_id = str(body.get("campaign_id") or "").strip()
        auto_find = bool(body.get("auto_find", True))
        requested_chunk = int(body.get("chunk_size") or CHUNK_DEFAULT_BYTES)
        chunk_size = max(CHUNK_MIN_BYTES, min(CHUNK_MAX_BYTES, requested_chunk))

        check_source_size(total_bytes)
        if shutil.disk_usage(root).free < total_bytes + 250 * 1024**2:
            raise ValueError("Not enough disk space for this upload and export working space.")

        plan = _safe_campaign_plan(campaign_id)
        ext = Path(raw_name).suffix.lower()
        if ext not in (".mp4", ".mov", ".m4v"):
            ext = ".mp4"

        upload_id = uuid.uuid4().hex
        stage = _chunk_dir(upload_id)
        stage.mkdir(parents=True, exist_ok=True)
        part_path = stage / "part.bin"
        part_path.touch()
        meta = {
            "upload_id": upload_id,
            "filename": Path(raw_name).name,
            "ext": ext,
            "total_bytes": total_bytes,
            "received_bytes": 0,
            "chunk_size": chunk_size,
            "campaign": plan,
            "auto_find": auto_find,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        (stage / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return jsonify(upload_id=upload_id, chunk_size=chunk_size, total_bytes=total_bytes), 201

    @app.put("/api/studio/sources/chunked/<upload_id>/chunk")
    def upload_chunked_source_part(upload_id: str):
        """Append or overwrite a single binary chunk at X-Chunk-Offset (idempotent for retries)."""
        stage = _chunk_dir(upload_id)
        meta_path = stage / "meta.json"
        part_path = stage / "part.bin"
        if not meta_path.is_file() or not part_path.is_file():
            abort(404, description="Chunked upload session not found or expired.")
        raw_offset = request.headers.get("X-Chunk-Offset")
        if raw_offset is None or not str(raw_offset).strip().isdigit():
            raise ValueError("Missing or invalid X-Chunk-Offset header.")
        offset = int(str(raw_offset).strip())

        lk = _chunk_lock(upload_id)
        with lk:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            total_bytes = int(meta["total_bytes"])
            if offset < 0 or offset >= total_bytes:
                raise ValueError("Chunk offset is out of bounds for this upload.")
            written = 0
            with part_path.open("r+b") as fp:
                fp.seek(offset)
                while True:
                    buf = request.stream.read(1024 * 1024)
                    if not buf:
                        break
                    written += len(buf)
                    if written > CHUNK_MAX_BYTES + 1024 * 1024:
                        raise ValueError("Chunk exceeds maximum allowed chunk size (32 MB).")
                    if offset + written > total_bytes:
                        raise ValueError("Chunk extends past declared total_bytes.")
                    fp.write(buf)
            if written == 0:
                raise ValueError("Empty chunk body received.")
            meta["received_bytes"] = max(int(meta.get("received_bytes", 0)), offset + written)
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            return jsonify(
                ok=True,
                upload_id=upload_id,
                offset=offset,
                written=written,
                received_bytes=meta["received_bytes"],
                total_bytes=total_bytes,
            )

    @app.post("/api/studio/sources/chunked/<upload_id>/complete")
    def complete_chunked_source_upload(upload_id: str):
        """Finalize a chunked upload, hash-check duplicates, and start Studio inspection."""
        stage = _chunk_dir(upload_id)
        meta_path = stage / "meta.json"
        part_path = stage / "part.bin"
        if not meta_path.is_file() or not part_path.is_file():
            abort(404, description="Chunked upload session not found or expired.")

        lk = _chunk_lock(upload_id)
        with lk:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            expected = int(meta["total_bytes"])
            actual = part_path.stat().st_size
            if actual != expected:
                raise ValueError(f"Upload incomplete ({actual} of {expected} bytes received). Please retry.")
            check_source_size(actual)

            h = hashlib.sha256()
            with part_path.open("rb") as fp:
                while True:
                    buf = fp.read(1024 * 1024)
                    if not buf:
                        break
                    h.update(buf)
            digest = h.hexdigest()

            id = uuid.uuid4().hex
            folder = root / id
            folder.mkdir(parents=True, exist_ok=True)
            ext = meta.get("ext") or ".mp4"
            dest = folder / f"source{ext}"
            try:
                with lock:
                    if any(s.get("hash") == digest for s in all_sources()):
                        shutil.rmtree(folder, ignore_errors=True)
                        raise ValueError("This source is already in Clip Studio.")
                    shutil.move(str(part_path), str(dest))
                    source = {
                        "id": id,
                        "filename": meta["filename"],
                        "video": str(dest),
                        "hash": digest,
                        "state": "inspecting",
                        "progress_pct": 10,
                        "progress_stage": "Inspecting chunked upload...",
                        "error": "",
                        "moments": [],
                        "exports": [],
                        "cues": [],
                        "transcript_count": 0,
                        "auto_find": bool(meta.get("auto_find", True)),
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }
                    if meta.get("campaign"):
                        source["campaign"] = meta["campaign"]
                    save(source)
            finally:
                shutil.rmtree(stage, ignore_errors=True)
                with chunk_locks_guard:
                    chunk_locks.pop(upload_id, None)

        auto_find_flag = bool(meta.get("auto_find", True))

        def prepare_chunked():
            inspect(id)
            if auto_find_flag:
                auto_find_and_keep_work(id)

        executor.submit(task, id, prepare_chunked)
        return jsonify(id=id, bytes=actual), 202

    @app.delete("/api/studio/sources/chunked/<upload_id>")
    def abort_chunked_source_upload(upload_id: str):
        """Clean up an abandoned or failed chunked upload staging directory."""
        stage = _chunk_dir(upload_id)
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        with chunk_locks_guard:
            chunk_locks.pop(upload_id, None)
        return jsonify(ok=True)

    @app.post("/api/studio/sources/preview-url")
    def preview_source_from_url():
        """Fast oEmbed preview (title, thumbnail, author, canonical URL) before grabbing a YouTube/TikTok link."""
        from campaign_sources import extract_first_url, preview_source_url
        from security_guard import assert_public_http_url
        body = request.get_json(silent=True) or {}
        raw_in = str(body.get("url") or "").strip()
        url = assert_public_http_url(extract_first_url(raw_in) or raw_in)
        return jsonify(preview_source_url(url))

    @app.post("/api/studio/sources/import-url")
    def import_source_from_url():
        """Download a public YouTube, YouTube Shorts, TikTok, Instagram, Drive, Dropbox, or HTTPS MP4 URL into Clip Studio."""
        from campaign_sources import (
            extract_first_url,
            resolve_source_url,
            preview_source_url,
            download_campaign_source,
            parse_timestamp_seconds,
            format_timestamp,
        )
        from security_guard import assert_public_http_url
        body = request.get_json(silent=True) or {}
        raw_in = str(body.get("url") or "").strip()
        url = assert_public_http_url(extract_first_url(raw_in) or raw_in)
        item = resolve_source_url(url)
        if not item.get("downloadable"):
            raise ValueError(item.get("note") or "This video link cannot be downloaded automatically on this server.")
        if item.get("url"):
            assert_public_http_url(item["url"])
        if shutil.disk_usage(data).free < EXPORT_RESERVE_BYTES:
            raise ValueError("Free at least 250 MB before downloading a source video.")

        start_sec = parse_timestamp_seconds(body.get("start_time"))
        end_sec = parse_timestamp_seconds(body.get("end_time"))
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            raise ValueError("End time must be after Start time.")

        # Try fast oEmbed preview to grab real title & canonical short-link URL when filename wasn't supplied
        custom_name = str(body.get("filename") or "").strip()
        real_title = ""
        if not custom_name and item.get("kind") in ("youtube_video", "tiktok_video", "twitch_video", "kick_video"):
            try:
                prev = preview_source_url(url)
                real_title = prev.get("title") or ""
                if prev.get("suggested_filename"):
                    custom_name = prev["suggested_filename"]
                if prev.get("url"):
                    item["url"] = assert_public_http_url(prev["url"])
            except Exception:
                pass
        filename = custom_name or item.get("filename") or "imported-source.mp4"
        if start_sec is not None or end_sec is not None:
            stem = Path(filename).stem
            s_tag = format_timestamp(start_sec or 0).replace(":", "-")
            e_tag = format_timestamp(end_sec).replace(":", "-") if end_sec is not None else "end"
            filename = f"{stem}_{s_tag}_to_{e_tag}.mp4"

        campaign_id = str(body.get("campaign_id") or "").strip()
        plan = _safe_campaign_plan(campaign_id)
        auto_find = bool(body.get("auto_find", True))
        cid = uuid.uuid4().hex
        folder = root / cid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "source.mp4"
        range_label = (
            f" ({format_timestamp(start_sec or 0)} – {format_timestamp(end_sec) if end_sec is not None else 'end'})"
            if (start_sec is not None or end_sec is not None)
            else ""
        )
        with lock:
            source = {
                "id": cid,
                "filename": filename,
                "video": str(path),
                "hash": "pending-" + cid,
                "state": "downloading",
                "progress_pct": 10,
                "progress_stage": f"Downloading video{range_label}...",
                "error": "",
                "moments": [],
                "exports": [],
                "cues": [],
                "transcript_count": 0,
                "source_url": item.get("url"),
                "source_title": real_title,
                "auto_find": auto_find,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            if plan:
                source["campaign"] = plan
                if plan.get("rules_complete"):
                    source["editing_approach"] = "campaign"
            save(source)

        def on_progress(pct, stage):
            with lock:
                latest = get(cid)
                if latest and latest.get("state") == "downloading":
                    latest.update(progress_pct=pct, progress_stage=stage)
                    save(latest)

        def download_and_prepare():
            download_campaign_source(
                item,
                path,
                max_bytes=SOURCE_UPLOAD_BYTES,
                start_sec=start_sec,
                end_sec=end_sec,
                progress_cb=on_progress,
            )
            digest = _fast_file_hash(path)
            with lock:
                latest = get(cid)
                if any(s.get("id") != cid and s.get("hash") == digest for s in all_sources()):
                    path.unlink(missing_ok=True)
                    raise ValueError("This video is already in Clip Studio.")
                resolved_fn = str(item.get("resolved_filename") or "").strip()
                if not resolved_fn and "frameio-source" in str(latest.get("filename") or "").lower() and plan and plan.get("title"):
                    safe_ct = re.sub(r"[^A-Za-z0-9 _-]+", "", str(plan["title"])).strip()[:80]
                    if safe_ct:
                        resolved_fn = f"{safe_ct}.mp4"
                if resolved_fn and ("frameio-source" in str(latest.get("filename") or "").lower() or "imported-source" in str(latest.get("filename") or "").lower()):
                    latest["filename"] = resolved_fn
                    if not latest.get("source_title"):
                        latest["source_title"] = Path(resolved_fn).stem
                latest.update(hash=digest, state="inspecting", progress_pct=45, progress_stage="Inspecting downloaded video...")
                save(latest)
            inspect(cid)
            if auto_find:
                auto_find_and_keep_work(cid)

        executor.submit(task, cid, download_and_prepare)
        return jsonify(ok=True, id=cid, filename=filename), 202

    def _fast_file_hash(file_path):
        """Fast SHA-256 fingerprint using file size + first/last 4 MB (instant even on 10 GB MP4s)."""
        h = hashlib.sha256()
        size = file_path.stat().st_size
        h.update(f"local:{size}:".encode())
        chunk = 4 * 1024 * 1024
        with file_path.open("rb") as f:
            h.update(f.read(chunk))
            if size > chunk:
                f.seek(max(chunk, size - chunk))
                h.update(f.read(chunk))
        return h.hexdigest()

    @app.post("/api/studio/sources/pick-local")
    def pick_local_source():
        if os.name != "nt":
            raise ValueError("Native file picker is only available on Windows.")
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$f = New-Object System.Windows.Forms.Form; $f.TopMost = $true; $f.Opacity = 0; $f.ShowInTaskbar = $false; "
            "$d = New-Object System.Windows.Forms.OpenFileDialog; "
            "$d.Title = 'Select source MP4 for Clip Studio (500 MB to 10 GB)'; "
            "$d.Filter = 'MP4 videos (*.mp4)|*.mp4'; "
            "if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.FileName }; "
            "$f.Dispose()"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", script],
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        picked = proc.stdout.strip()
        return jsonify(ok=True, path=picked, cancelled=not bool(picked))

    @app.post("/api/studio/sources/local")
    def import_local_source():
        body = request.get_json(silent=True) or {}
        raw_path = str(body.get("path", "")).strip().strip('"')
        if not raw_path:
            raise ValueError("Choose a local MP4 file path.")
        local_path = Path(raw_path).resolve()
        if not local_path.is_file() or local_path.suffix.lower() not in (".mp4", ".mov", ".m4v"):
            raise ValueError("Choose an existing MP4 or MOV source video (64 KB to 10 GB).")
        size = local_path.stat().st_size
        check_source_size(size)
        if shutil.disk_usage(data).free < EXPORT_RESERVE_BYTES:
            raise ValueError("Not enough disk space: leave at least 500 MB free for exports.")
        campaign_id = str(body.get("campaign_id", "")).strip()
        plan = campaign_plan(app.config['CAMPAIGNS'], campaign_id) if campaign_id else None
        digest = _fast_file_hash(local_path)
        id = uuid.uuid4().hex
        folder = root / id
        folder.mkdir()
        with lock:
            if any(s.get("hash") == digest or s.get("video") == str(local_path) for s in all_sources()):
                folder.rmdir()
                raise ValueError("This source is already in Clip Studio.")
            source = {
                "id": id,
                "filename": local_path.name,
                "video": str(local_path),
                "linked_local": True,
                "hash": digest,
                "state": "inspecting",
                "error": "",
                "moments": [],
                "exports": [],
                "cues": [],
                "transcript_count": 0,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            if plan:
                source["campaign"] = plan
                if plan.get("rules_complete"):
                    source["editing_approach"] = "campaign"
            source["auto_find"] = bool(plan and body.get("auto_find"))
            save(source)

        def prepare_source():
            inspect(id)
            if source["auto_find"] and get(id).get("info", {}).get("audio"):
                with lock:
                    latest = get(id)
                    latest.update(state="transcribing")
                    save(latest)
                transcribe_work(id)

        executor.submit(task, id, prepare_source)
        return jsonify(id=id), 202

    def _source_removable(source):
        """True when nothing is actively in progress and no pending automatic drafts."""
        if source.get("state") in ("downloading", "inspecting", "transcribing", "rendering", "cancelling", "analysing_music", "automatic"):
            return False
        for exp in source.get('exports', []):
            if exp.get('state') in ('rendering', 'cancelling'):
                return False
            if exp.get('automatic') and exp.get('automatic_decision') == 'pending' and exp.get('state') == 'ready':
                return False
        return True

    def _delete_source_files(id):
        folder = (root / id).resolve()
        if not re.fullmatch(r'[a-f0-9]{32}', id) or not folder.is_relative_to(root.resolve()):
            raise ValueError('Unsafe source path; nothing was deleted.')
        if folder.exists():
            try:
                shutil.rmtree(folder)
            except OSError:
                raise ValueError('Close source files in other apps and try again.') from None

    @app.post('/api/studio/<id>/delete')
    def delete_source(id):
        """Remove a source video and all its local files from Clip Studio."""
        with lock:
            source = get(id)
            if not _source_removable(source):
                raise ValueError(
                    'Wait for the current task to finish and accept or decline any automatic drafts before removing this source.'
                )
            _delete_source_files(id)
            with store.connect() as db:
                db.execute('DELETE FROM studio WHERE id=?', (id,))
        return jsonify(ok=True)

    @app.post('/api/studio/clear-sent')
    def clear_sent_sources():
        """Remove all sources whose exports have all been sent to the library (or have none pending)."""
        removed = 0
        with lock:
            sources = all_sources()
            for source in sources:
                if not _source_removable(source):
                    continue
                # Keep sources that still have un-sent ready exports
                unsent = [
                    e for e in source.get('exports', [])
                    if not e.get('review_archived_at') and e['state'] == 'ready'
                    and e.get('automatic_decision') != 'declined'
                ]
                if unsent:
                    continue
                try:
                    _delete_source_files(source['id'])
                except ValueError:
                    continue
                with store.connect() as db:
                    db.execute('DELETE FROM studio WHERE id=?', (source['id'],))
                removed += 1
        return jsonify(ok=True, removed=removed)

    @app.post("/api/studio/<id>/inspect")
    def retry_inspect(id):
        with lock:
            source=get(id);require_idle(source);source.update(state="inspecting",error="");save(source)
        executor.submit(task,id,lambda:inspect(id));return jsonify(ok=True),202

    _preview_locks_guard = threading.Lock()
    _preview_locks: dict[str, threading.Lock] = {}
    _probe_fmt_cache: dict[tuple[str, int], tuple[str, str]] = {}

    def _preview_lock_for(key: str) -> threading.Lock:
        with _preview_locks_guard:
            lk = _preview_locks.get(key)
            if lk is None:
                if len(_preview_locks) > 256:
                    _preview_locks.clear()
                lk = threading.Lock()
                _preview_locks[key] = lk
            return lk

    def _browser_playable_source_video(src_obj: dict) -> Path:
        raw_p = Path(str(src_obj.get("video") or ""))
        if not raw_p.is_file():
            abort(404)
        ext = raw_p.suffix.lower()
        st = raw_p.stat()
        cache_key = (str(raw_p), int(st.st_mtime_ns))
        cached = _probe_fmt_cache.get(cache_key)
        if cached is not None:
            codec, pix_fmt = cached
        else:
            info = src_obj.get("info") if isinstance(src_obj.get("info"), dict) else {}
            codec = str(info.get("codec") or "").strip().lower()
            pix_fmt = str(info.get("pix_fmt") or "").strip().lower()
            if not codec or not pix_fmt:
                try:
                    pr = json.loads(
                        run([
                            "ffprobe", "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=codec_name,pix_fmt", "-of", "json", str(raw_p),
                        ], timeout=12)
                    )
                    st0 = (pr.get("streams") or [{}])[0]
                    codec = str(st0.get("codec_name") or codec).strip().lower()
                    pix_fmt = str(st0.get("pix_fmt") or pix_fmt).strip().lower()
                except Exception:
                    pass
            if len(_probe_fmt_cache) > 256:
                _probe_fmt_cache.clear()
            _probe_fmt_cache[cache_key] = (codec, pix_fmt)
        # Windows Edge WebView2 & Chrome render HEVC/H.265, 10-bit/4:4:4 H.264, AV1, or MKV as a black screen
        non_8bit_420 = bool(pix_fmt and pix_fmt not in ("yuv420p", "yuvj420p", "nv12"))
        needs_proxy = (
            ext in (".mkv", ".avi", ".flv", ".ts")
            or codec in ("hevc", "h265", "av1", "av01", "mpeg4", "prores", "dnxhd")
            or non_8bit_420
        )
        if not needs_proxy:
            return raw_p
        proxy_p = raw_p.parent / "preview-h264.mp4"
        if proxy_p.is_file() and proxy_p.stat().st_size > 1024 and proxy_p.stat().st_mtime >= st.st_mtime:
            return proxy_p
        with _preview_lock_for(f"vid:{src_obj.get('id') or raw_p}"):
            if proxy_p.is_file() and proxy_p.stat().st_size > 1024 and proxy_p.stat().st_mtime >= st.st_mtime:
                return proxy_p
            tmp_proxy = raw_p.parent / f"preview-h264.{uuid.uuid4().hex[:8]}.tmp.mp4"
            try:
                run([
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    "-i", str(raw_p),
                    "-vf", "scale='min(1280,iw)':-2:flags=fast_bilinear,format=yuv420p",
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                    "-movflags", "+faststart", str(tmp_proxy),
                ], timeout=240)
                if tmp_proxy.is_file() and tmp_proxy.stat().st_size > 1024:
                    os.replace(tmp_proxy, proxy_p)
                    return proxy_p
            except Exception:
                tmp_proxy.unlink(missing_ok=True)
        return raw_p

    @app.get("/api/studio/<id>/video")
    def source_video(id):
        src_obj = get(id)
        path = _browser_playable_source_video(src_obj)
        mime = {
            ".mov": "video/quicktime",
            ".m4v": "video/x-m4v",
            ".webm": "video/webm",
            ".mkv": "video/x-matroska",
        }.get(path.suffix.lower(), "video/mp4")
        return send_file(path, mimetype=mime, conditional=True)

    @app.get("/api/studio/<id>/poster")
    def source_poster(id):
        src_obj = get(id)
        raw_p = Path(str(src_obj.get("video") or ""))
        if not raw_p.is_file():
            abort(404)
        poster_p = raw_p.parent / "poster.jpg"
        raw_mtime = raw_p.stat().st_mtime
        if not (poster_p.is_file() and poster_p.stat().st_size > 512 and poster_p.stat().st_mtime >= raw_mtime):
            with _preview_lock_for(f"poster:{id}"):
                if not (poster_p.is_file() and poster_p.stat().st_size > 512 and poster_p.stat().st_mtime >= raw_mtime):
                    dur = float((src_obj.get("info") or {}).get("duration") or 0.0)
                    seek_t = min(2.5, max(0.1, dur * 0.15)) if dur > 0 else 0.5
                    tmp_jpg = raw_p.parent / f"poster.{uuid.uuid4().hex[:8]}.tmp.jpg"
                    try:
                        run([
                            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                            "-ss", f"{seek_t:.2f}", "-i", str(raw_p),
                            "-frames:v", "1", "-vf", "scale='min(960,iw)':-2", "-q:v", "4", str(tmp_jpg),
                        ], timeout=20)
                        if tmp_jpg.is_file() and tmp_jpg.stat().st_size > 512:
                            os.replace(tmp_jpg, poster_p)
                    except Exception:
                        tmp_jpg.unlink(missing_ok=True)
        if not poster_p.is_file():
            abort(404)
        return send_file(poster_p, mimetype="image/jpeg", conditional=True)

    def ensure_energy(source):
        energy=source.get('audio_energy')
        if not energy and source.get('info',{}).get('audio') and Path(source.get('video','')).is_file():
            from audio_energy import analyze_audio_energy
            energy=analyze_audio_energy(source['video'])
            if energy:source['audio_energy']=energy
        return energy

    def apply_cues(id,cues,origin,preserve_kept=False):
        source=get(id)
        if source.get('campaign'):
            source['campaign']=campaign_plan(app.config['CAMPAIGNS'],source['campaign']['id'])
        prev_moments=list(source.get("moments") or [])
        if prev_moments:
            source.setdefault("moment_history",[]).append(prev_moments)
        energy=ensure_energy(source)
        bank=sound_catalog()
        kept=[m for m in prev_moments if m.get("feedback")=="keep"] if preserve_kept else []
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(campaign=source.get('campaign'), filename=source.get('filename', ''))
        except Exception:
            scout_refs = {'query': '', 'items': [], 'playbook': {}, 'prompt_block': ''}
        fresh=suggest(cues,source["info"]["duration"],source.get('campaign'),source.get('editing_approach','tight'),excluded=kept+source.get('removed_rejected_moments',[]),source_context=source.get('filename',''),audio_energy=energy,scout_refs=scout_refs)
        for m in fresh:
            m['sfx']=suggest_events(cues,m,bank,source.get('campaign'))
        merged_moments = kept + fresh if kept else fresh
        playbook = scout_refs.get('playbook') or {}
        if scout_refs.get('items'):
            source['scout_references'] = {
                'version': int(scout_refs.get('version') or 3),
                'query': scout_refs.get('query', ''),
                'count': len(scout_refs.get('items') or []),
                'summary': playbook.get('summary') or '',
                'playbook': playbook,
                'items': (scout_refs.get('items') or [])[:8],
            }
        source.update(cues=cues, transcript_count=len(cues), transcript_origin=origin, moments=merged_moments, state="ready", error="", progress_pct=100, progress_stage="Ready")
        save(source)

    @app.get('/api/studio/sounds')
    def sound_library():return jsonify(sounds=[{k:v for k,v in sound.items() if k!='path'} for sound in sound_catalog().values()])

    @app.get('/api/studio/sounds/<sound_id>/audio')
    def sound_audio(sound_id):
        item=sound_catalog().get(sound_id)
        if not item:abort(404)
        return send_file(item['path'],mimetype='audio/mpeg',conditional=True)

    @app.post('/api/studio/<id>/moments/<moment_id>/sounds')
    def save_sounds(id,moment_id):
        with lock:
            source=get(id);require_idle(source)
            moment=next((m for m in source['moments'] if m['id']==moment_id),None)
            if not moment:abort(404)
            body=request.get_json(silent=True) or {};bank=sound_catalog()
            events=suggest_events(source.get('cues',[]),moment,bank,source.get('campaign')) if body.get('suggest') is True else body.get('events',[])
            moment['sfx']=validate_events(events,moment['end']-moment['start'],bank,source.get('campaign'));save(source)
        return jsonify(ok=True,events=moment['sfx'])

    @app.post('/api/studio/<id>/campaign')
    def attach_campaign(id):
        body=request.get_json(silent=True) or {};campaign_id=body.get('campaign_id','')
        plan=campaign_plan(app.config['CAMPAIGNS'],campaign_id) if campaign_id else None
        with lock:
            source=get(id);require_idle(source)
            source['campaign']=plan
            # Existing Keep/Reject decisions and exports remain unchanged.
            save(source)
        return jsonify(ok=True)

    def transcribe_work(id, allow_local_fallback=True):
        from local_transcription import transcription_command
        from transcript_quality import build_whisper_prompt
        source=get(id)
        folder=root/id/('transcript-'+uuid.uuid4().hex)
        prompt_hint=build_whisper_prompt(
            filename=source.get('source_title') or source.get('filename',''),
            campaign=source.get('campaign'),
        )
        used_groq = False
        groq_err = ""
        if vault is not None:
            try:
                from groq_ai import transcribe_via_groq
                used_groq = transcribe_via_groq(vault, source['video'], folder, prompt_hint=prompt_hint)
            except Exception as exc:
                groq_err = str(exc)
                used_groq = False
        if not used_groq:
            cmd = (
                None
                if (not allow_local_fallback or _is_low_ram_cloud())
                else transcription_command(source['video'],folder,data_dir=data,voyager_path=shutil.which('voyager'),prompt_hint=prompt_hint)
            )
            if not cmd:
                shutil.rmtree(folder, ignore_errors=True)
                if groq_err:
                    raise ValueError(f"Groq Whisper failed: {groq_err}")
                raise ValueError('No speech detected in audio, or Groq Whisper is unavailable. Check AI Settings or import an SRT.')
            run(cmd,timeout=1800)
        with lock:
            latest=get(id);latest.update(progress_pct=75,progress_stage='Analysing speech & finding hooks...');save(latest)
        transcript=json.loads((folder/'transcript.json').read_text(encoding='utf-8-sig'))
        cues=normalized_cues(transcript,source['info']['duration'],keep_word_times=True)
        model_used = transcript.get('model') or 'distil-large-v3'
        origin_label = 'Groq Whisper Turbo (fast cloud transcription)' if used_groq else f'Local transcription ({model_used} · review the words)'
        with lock:apply_cues(id,cues,origin_label)

    def auto_find_and_keep_work(id):
        """End-to-end auto-clip prep: Transcribe (if needed) -> AI + Scout hooks -> Auto-Keep top picks -> Short-clip fallback."""
        source = get(id)
        if not source or not source.get("info"):
            return
        duration = float((source.get("info") or {}).get("duration") or 0.0)
        has_audio = bool((source.get("info") or {}).get("audio"))

        # 1. Transcribe if not already transcribed
        if has_audio and not source.get("cues"):
            with lock:
                latest = get(id)
                latest.update(state="transcribing", progress_pct=55, progress_stage="Transcribing audio via Groq Whisper...")
                save(latest)
            try:
                transcribe_work(id, allow_local_fallback=False)
            except Exception as exc:
                app.logger.warning("Auto-transcribe skipped for %s: %s", id, exc)

        # 2. Run AI + Scout moment discovery if AI is configured and we have transcript cues
        source = get(id)
        cues = list(source.get("cues") or [])
        used_ai = False
        if vault is not None and cues:
            try:
                from groq_ai import suggest_moments_unified, get_ai_settings
                ai_st = get_ai_settings(vault)
                if ai_st.get("groq_configured") or ai_st.get("gemini_configured"):
                    with lock:
                        latest = get(id)
                        latest.update(state="transcribing", progress_pct=82, progress_stage="AI + Scout finding best viral hooks...")
                        save(latest)
                    campaign = source.get("campaign")
                    if campaign:
                        try:
                            campaign = campaign_plan(app.config["CAMPAIGNS"], campaign["id"])
                        except Exception:
                            pass
                    filename = source.get("filename", "")
                    try:
                        from campaign_scout import scout_viral_references
                        scout_refs = scout_viral_references(campaign=campaign, filename=filename)
                    except Exception:
                        scout_refs = {"query": "", "items": [], "prompt_block": ""}
                    automatic_ids = {e["moment"]["id"] for e in source.get("exports", []) if e.get("automatic")}
                    reviewed = [m for m in source.get("moments", []) if m.get("feedback") in ("keep", "reject") or m["id"] in automatic_ids]
                    excluded = reviewed + source.get("removed_rejected_moments", [])
                    try:
                        energy = ensure_energy(source)
                    except Exception:
                        energy = None
                    fresh = suggest_moments_unified(
                        vault,
                        cues,
                        duration,
                        campaign=campaign,
                        excluded=excluded,
                        filename=filename,
                        scout_refs=scout_refs,
                        audio_energy=energy,
                    )
                    if fresh:
                        bank = sound_catalog()
                        for m in fresh:
                            m["sfx"] = suggest_events(cues, m, bank, campaign)
                        playbook = scout_refs.get("playbook") or {}
                        ref_summary = {
                            "version": int(scout_refs.get("version") or 3),
                            "query": scout_refs.get("query", ""),
                            "count": len(scout_refs.get("items") or []),
                            "summary": playbook.get("summary") or "",
                            "playbook": playbook,
                            "items": (scout_refs.get("items") or [])[:8],
                        }
                        with lock:
                            latest = get(id)
                            latest["moments"] = reviewed + fresh
                            latest["scout_references"] = ref_summary
                            save(latest)
                        used_ai = True
            except Exception as exc:
                app.logger.warning("Auto AI+Scout fallback to local hooks for %s: %s", id, exc)

        # 3. Auto-keep top discovered moments (and create a kept Full-Clip moment for short action/music clips with sparse speech)
        with lock:
            latest = get(id)
            moments = list(latest.get("moments") or [])
            if not moments and duration >= 3.0:
                clip_end = min(duration, 60.0) if duration > 65.0 else duration
                clean_hook = (
                    str(latest.get("source_title") or "").strip()
                    or Path(str(latest.get("filename") or "Full clip")).stem.replace("_", " ").strip()
                )[:80] or "Full highlight clip"
                fallback_m = validate_moment(
                    {"start": 0.0, "end": clip_end, "hook": clean_hook, "crop_x": 50, "feedback": "keep"},
                    duration,
                )
                fallback_m.update(id=uuid.uuid4().hex, reason="Auto full-clip cut (short / action video)", rank=1, score=85)
                moments = [fallback_m]
            else:
                kept_count = sum(1 for m in moments if m.get("feedback") == "keep")
                target_keep = 5 if used_ai else 3
                for m in moments:
                    if kept_count >= target_keep:
                        break
                    if m.get("feedback") not in ("keep", "reject"):
                        m["feedback"] = "keep"
                        kept_count += 1
            latest.update(
                moments=moments,
                state="ready",
                error="",
                progress_pct=100,
                progress_stage=f"Ready · {sum(1 for m in moments if m.get('feedback') == 'keep')} hook(s) ready for 1-tap Render",
            )
            save(latest)

    @app.post("/api/studio/<id>/auto-prepare")
    def auto_prepare_source(id):
        """1-Tap Auto-Find & Keep: Transcribe -> AI + Scout -> Auto-Keep top hooks."""
        with lock:
            source = get(id)
            require_idle(source)
            if not source.get("info"):
                raise ValueError("Inspect the video first.")
            source.update(state="transcribing", progress_pct=45, progress_stage="Auto-preparing viral hooks...")
            save(source)
        executor.submit(task, id, lambda: auto_find_and_keep_work(id))
        return jsonify(ok=True), 202

    def _prepare_export_for_moment(source, moment, body_opts, send_platforms):
        """Build a validated export dictionary for a moment using Gemini x Groq render_recipe defaults."""
        from render_enhancements import settings as enhancement_settings
        recipe = moment.get("render_recipe") if isinstance(moment.get("render_recipe"), dict) else {}
        plan = source.get("campaign")
        has_cues = bool(source.get("cues"))

        raw_me = body_opts.get("mini_edit") if isinstance(body_opts.get("mini_edit"), dict) else None
        if raw_me is None and recipe.get("mini_edit_enabled") and not music_block_reason(plan):
            raw_me = {
                "enabled": True,
                "style": str(recipe.get("mini_edit_style") or "beat_drop"),
            }
        me_enabled = bool(raw_me and raw_me.get("enabled"))
        with_captions = (
            False
            if (me_enabled and raw_me.get("pure_no_captions"))
            else (has_cues and (body_opts.get("captions", True) is not False))
        )
        try:
            check_campaign(plan, moment, with_captions)
        except ValueError:
            # If campaign forbids captions or requires captions, adapt automatically if possible
            if plan and plan.get("captions") == "forbidden":
                with_captions = False
                check_campaign(plan, moment, with_captions)
            else:
                raise

        topic_warn = None
        if plan and plan.get("topics"):
            speech = " ".join(
                c["text"] for c in source.get("cues", []) if c["start"] < moment["end"] and c["end"] > moment["start"]
            )
            if not topic_match(speech, plan) and not topic_match(source.get("filename", ""), plan):
                topic_warn = "Speech did not literally mention campaign keywords (allowed — double-check clip fits the brief)."

        editorial_review = {
            "confirmed_at": datetime.now(timezone.utc).isoformat(),
            "criteria": "Gemini x Groq Co-Director prompt match, cold-open hook & clean ending",
            "kind": "co_director_prompt",
        }
        export = {
            "id": uuid.uuid4().hex,
            "state": "rendering",
            "moment": dict(moment),
            "variants": ["crop", "fit"],
            "captions": with_captions,
            "editorial_review": editorial_review,
            "warnings": ([topic_warn] if topic_warn else []),
            "engagement_features": features(moment, source.get("cues", [])),
            "engagement_feature_kind": "transcript" if has_cues else "metadata_only",
            "prompt_generated": True,
        }

        if has_cues:
            cues_sorted = sorted(source["cues"], key=lambda c: float(c.get("start", 0.0)))
            src_dur = float(source["info"].get("duration") or export["moment"]["end"])
            max_allowed = float((plan or {}).get("max_seconds") or 75.0)
            s_t = float(export["moment"]["start"])
            e_t = float(export["moment"]["end"])
            for idx_c, c in enumerate(cues_sorted):
                cs, ce = float(c.get("start", 0.0)), float(c.get("end", 0.0))
                if cs < s_t < ce and (s_t - cs) <= 0.65:
                    prev_end = float(cues_sorted[idx_c - 1].get("end", 0.0)) if idx_c > 0 else 0.0
                    cand_s = max(prev_end, max(0.0, round(cs - 0.04, 3)))
                    if e_t - cand_s <= max_allowed:
                        s_t = cand_s
                    break
            for idx_c, c in enumerate(cues_sorted):
                cs, ce = float(c.get("start", 0.0)), float(c.get("end", 0.0))
                if cs < e_t < ce and (ce - e_t) <= 0.85:
                    next_start = float(cues_sorted[idx_c + 1].get("start", src_dur)) if idx_c + 1 < len(cues_sorted) else src_dur
                    cand_e = min(next_start, min(src_dur, round(ce + 0.08, 3)))
                    if cand_e - s_t <= max_allowed:
                        e_t = cand_e
                    break
            export["moment"]["start"] = s_t
            export["moment"]["end"] = e_t

        export["moment"]["auto_reframe"] = bool(body_opts.get("auto_reframe", True))
        export["moment"]["trim_silence"] = bool(body_opts.get("trim_silence", True) and has_cues)

        req_cap_style = str(body_opts.get("caption_style") or "").strip().lower()
        rec_cap_style = str(recipe.get("caption_style") or "").strip().lower()
        if req_cap_style in ALL_STYLES and body_opts.get("explicit_caption_style"):
            chosen_style = req_cap_style
        elif rec_cap_style in ALL_STYLES:
            chosen_style = rec_cap_style
        else:
            chosen_style = reserve_caption_style(store) if with_captions else "clean_reveal"
        export["moment"]["caption_style"] = chosen_style

        policy = zoom_policy(source)
        low_ram = _is_low_ram_cloud()
        export["fps"] = 30 if (low_ram or int(body_opts.get("fps") or 60) < 60) else 60
        export["moment"]["fps"] = export["fps"]
        export["moment"]["finishing"] = enhancement_settings({**body_opts, "fps": export["fps"]}, plan, default_smart_hdr=not low_ram)
        requested_zooms = body_opts.get("zoom_cuts", policy["default_on"]) is True
        if not requested_zooms and not policy["default_on"]:
            export["moment"]["zoom_note"] = policy["reason"]

        snapped_moment = export["moment"]
        snapped_dur = snapped_moment["end"] - snapped_moment["start"]
        if me_enabled:
            from mini_edit import detect_clip_hook_drop, VALID_STYLE_IDS
            me_style = str(raw_me.get("style") or "beat_drop").strip().lower()
            if me_style not in VALID_STYLE_IDS:
                me_style = "beat_drop"
            me_drop = raw_me.get("drop_time")
            if me_drop is None or str(me_drop).strip() == "":
                me_drop = detect_clip_hook_drop(
                    source["video"],
                    cues=source.get("cues"),
                    clip_start=snapped_moment["start"],
                    clip_duration=snapped_dur,
                )["drop_time"]
            else:
                try:
                    me_drop = float(me_drop)
                except (TypeError, ValueError):
                    raise ValueError("Enter a valid Mini-Edit drop time in seconds.") from None
            me_track_id = str(raw_me.get("track_id") or "").strip() or None
            if me_track_id and music_block_reason(plan):
                me_track_id = None
            me_cfg = {
                "enabled": True,
                "style": me_style,
                "transition_preset": str(raw_me.get("transition_preset") or "auto").strip().lower(),
                "drop_time": round(float(me_drop), 2),
                "track_id": me_track_id,
                "song_drop_sec": raw_me.get("song_drop_sec"),
                "song_mode": "drop_only" if raw_me.get("song_mode") == "drop_only" else "buildup",
                "edit_music_volume": raw_me.get("edit_music_volume", 85),
                "edit_clip_volume": raw_me.get("edit_clip_volume", 35),
                "hook_music_volume": raw_me.get("hook_music_volume"),
                "isolate_vocals": raw_me.get("isolate_vocals"),
                "hook_caption": str(raw_me.get("hook_caption") or "").strip()[:96],
                "hook_caption_duration": raw_me.get("hook_caption_duration"),
                "hide_captions_after_drop": raw_me.get("hide_captions_after_drop", True) is not False,
                "pure_no_captions": bool(raw_me.get("pure_no_captions")),
                "impact_text": str(raw_me.get("impact_text") or "").strip()[:32],
            }
            export["moment"]["mini_edit"] = me_cfg
            export["mini_edit"] = me_cfg

        music = source.get("music")
        blocked_music = music_block_reason(plan)
        if music and blocked_music:
            music = None
        if music and (music["duration"] - music["offset"] >= snapped_dur):
            export["moment"]["music"] = dict(music)
        else:
            music = None
        beats = relative_beats(music, snapped_dur) if music else None
        export["moment"]["zoom_cuts"] = plan_zoom_cuts(source.get("cues", []), snapped_moment, plan, beats=beats) if requested_zooms else []
        export["moment"]["zoom_blocked"] = not zoom_allowed(plan)
        export["moment"]["zoom_block_reason"] = zoom_block_reason(plan)
        export["moment"]["sfx"] = validate_events(moment.get("sfx", []), snapped_dur, sound_catalog(), plan)

        req_framing = str(body_opts.get("framing_mode") or "").strip().lower()
        if req_framing not in ("vlog_action", "podcast_hybrid", "fit", "crop"):
            req_framing = str(recipe.get("framing_mode") or "auto").strip().lower()
        if req_framing not in ("auto", "vlog_action", "podcast_hybrid", "fit", "crop"):
            req_framing = "auto"
        export["moment"]["framing_mode"] = req_framing

        req_cap_density = str(body_opts.get("caption_density") or "").strip().lower()
        if req_cap_density not in ("full", "keywords"):
            req_cap_density = str(recipe.get("caption_density") or "full").strip().lower()
        if req_cap_density not in ("full", "keywords"):
            req_cap_density = "full"
        export["moment"]["caption_density"] = req_cap_density

        if plan:
            export["campaign"] = plan
            export["variants"] = ["fit"] if plan.get("layout") == "fit" else ["crop", "fit"]
        if req_framing == "fit" or (plan and plan.get("layout") == "fit"):
            export["moment"]["render_variant"] = "fit"
            export["variants"] = ["fit"]
        elif req_framing in ("crop", "podcast_hybrid", "vlog_action") and (not plan or plan.get("layout") != "fit"):
            export["moment"]["render_variant"] = "crop"
            export["variants"] = ["crop"]
        else:
            export["variants"] = ["crop", "fit"]

        export["progress_pct"] = 10
        export["progress_stage"] = "Queued by Gemini × Groq Co-Director..."
        return export

    def prompt_clips_work(id, user_prompt: str, clip_count: int, auto_render: bool, auto_send: bool, body_opts: dict, send_platforms: list):
        """End-to-end Prompt-to-Clips Co-Director:
        Groq Whisper (if needed) -> Groq Transcript Hunter -> Gemini Vision Hook & Framing Architect -> Sequential Multi-Clip Render."""
        from prompt_director import run_prompt_co_director

        source = get(id)
        if not source or not source.get("info"):
            raise ValueError("Inspect the video first.")
        duration = float((source.get("info") or {}).get("duration") or 0.0)
        has_audio = bool((source.get("info") or {}).get("audio"))

        # 1. Auto-transcribe with Groq Whisper if audio exists and transcript is missing
        if has_audio and not source.get("cues"):
            with lock:
                latest = get(id)
                latest.update(
                    state="automatic",
                    progress_pct=22,
                    progress_stage="1/4 Groq Whisper transcribing video audio...",
                )
                save(latest)
            try:
                transcribe_work(id, allow_local_fallback=False)
            except Exception as exc:
                app.logger.warning("Prompt Co-Director auto-transcribe skipped for %s: %s", id, exc)
            with lock:
                latest = get(id)
                latest.update(
                    state="automatic",
                    progress_pct=38,
                    progress_stage="2/4 Transcript ready · starting Groq + Gemini Co-Director...",
                )
                save(latest)

        # 2. Run Groq x Gemini Multimodal Co-Director
        with lock:
            source = get(id)
            if source.get("campaign"):
                try:
                    source["campaign"] = campaign_plan(app.config["CAMPAIGNS"], source["campaign"]["id"])
                    save(source)
                except Exception:
                    pass
            cues = list(source.get("cues") or [])
            campaign = source.get("campaign")
            filename = source.get("source_title") or source.get("filename", "")
            video_path = source.get("video", "")
            video_info = dict(source.get("info") or {})
            owner_uid = str(source.get("owner_user_id") or "").strip()
            # Only exclude explicitly rejected moments so prompt clips can still explore the whole video cleanly
            excluded = [m for m in source.get("moments", []) if m.get("feedback") == "reject"] + list(
                source.get("removed_rejected_moments") or []
            )
            try:
                energy = ensure_energy(source)
            except Exception:
                energy = None

        def _on_director_progress(pct: int, stage: str):
            with lock:
                cur = get(id)
                cur.update(state="automatic", progress_pct=int(pct), progress_stage=stage)
                save(cur)

        co_result = run_prompt_co_director(
            vault=vault,
            video_path=video_path,
            cues=cues,
            duration=duration,
            video_info=video_info,
            user_prompt=user_prompt,
            clip_count=clip_count,
            campaign=campaign,
            excluded=excluded,
            filename=filename,
            audio_energy=energy,
            data_dir=data,
            progress_cb=_on_director_progress,
        )

        chosen_moments = list(co_result.get("moments") or [])
        scout_refs = co_result.get("scout_references") or {}
        playbook = scout_refs.get("playbook") or {}
        ref_summary = {
            "version": int(scout_refs.get("version") or 3),
            "query": scout_refs.get("query", ""),
            "count": len(scout_refs.get("items") or []),
            "summary": playbook.get("summary") or "",
            "playbook": playbook,
            "items": (scout_refs.get("items") or [])[:8],
        }

        bank = sound_catalog()
        for m in chosen_moments:
            m["sfx"] = suggest_events(cues, m, bank, campaign)
            m["feedback"] = "keep"

        # 3. Save moments + queue sequential renders if auto_render is enabled
        queued_exports: list[tuple[dict, dict]] = []
        with lock:
            latest = get(id)
            automatic_ids = {e["moment"]["id"] for e in latest.get("exports", []) if e.get("automatic")}
            preserved = [
                m
                for m in latest.get("moments", [])
                if (m.get("feedback") in ("keep", "reject") or m["id"] in automatic_ids)
                and all(
                    max(0.0, min(float(m["end"]), float(nm["end"])) - max(float(m["start"]), float(nm["start"])))
                    / max(1e-6, min(float(m["end"]) - float(m["start"]), float(nm["end"]) - float(nm["start"])))
                    < 0.30
                    for nm in chosen_moments
                )
            ]
            latest.setdefault("moment_history", []).append(list(latest.get("moments") or []))
            # Put newly generated prompt moments at the top so they are immediately visible!
            latest["moments"] = chosen_moments + preserved
            if ref_summary["count"]:
                latest["scout_references"] = ref_summary

            prompt_run_meta = {
                "id": uuid.uuid4().hex,
                "prompt": co_result["prompt"],
                "co_director_label": co_result["co_director_label"],
                "models_used": co_result["models_used"],
                "video_archetype": co_result["video_archetype"],
                "director_summary": co_result["director_summary"],
                "scout_query": co_result.get("scout_query") or "",
                "scout_count": int(co_result.get("scout_count") or 0),
                "scout_visual_refs": int(co_result.get("scout_visual_refs") or 0),
                "person_scan_frames": int(co_result.get("person_scan_frames") or 0),
                "person_scan_matches": int(co_result.get("person_scan_matches") or 0),
                "person_scan_subject": str(co_result.get("person_scan_subject") or ""),
                "moment_ids": [m["id"] for m in chosen_moments],
                "export_ids": [],
                "sent_clip_ids": [],
                "auto_render": bool(auto_render),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }

            if auto_render:
                if shutil.disk_usage(data).free < EXPORT_RESERVE_BYTES:
                    latest["last_prompt_run"] = prompt_run_meta
                    latest.update(
                        state="ready",
                        progress_pct=100,
                        progress_stage=f"Found {len(chosen_moments)} prompt clip(s) (free 250 MB disk space to render)",
                    )
                    save(latest)
                    return

                prep_errors: list[str] = []
                for m in chosen_moments:
                    try:
                        ex = _prepare_export_for_moment(latest, m, body_opts, send_platforms)
                    except Exception as exc:  # one campaign-rule/prep failure must not kill the batch
                        prep_errors.append(str(exc)[:200])
                        continue
                    ex["progress_stage"] = "Queued"
                    latest.setdefault("exports", []).append(ex)
                    prompt_run_meta["export_ids"].append(ex["id"])
                    ctrl = {"cancel": threading.Event(), "future": None}
                    active_renders[(id, ex["id"])] = ctrl
                    queued_exports.append((ex, ctrl))

                latest["last_prompt_run"] = prompt_run_meta
                if not queued_exports:
                    latest.update(
                        state="ready",
                        progress_pct=100,
                        progress_stage=f"Found {len(chosen_moments)} prompt clip(s) but none could render: "
                        + (prep_errors[0] if prep_errors else "export setup failed"),
                    )
                    save(latest)
                    return
                latest.update(
                    state="rendering",
                    error="",
                    progress_pct=68,
                    progress_stage=f"Rendering clip 1 of {len(queued_exports)} · {co_result['co_director_label']}...",
                )
                save(latest)
            else:
                latest["last_prompt_run"] = prompt_run_meta
                latest.update(
                    state="ready",
                    error="",
                    progress_pct=100,
                    progress_stage=f"Ready · {len(chosen_moments)} prompt clip(s) & hooks built by {co_result['co_director_label']}",
                )
                save(latest)
                return

        # 4. Sequential 512 MB RAM-Safe Rendering of all prompt clips
        total_q = len(queued_exports)
        rendered_ok = 0
        sent_ids: list[str] = []
        for idx_q, (export, ctrl) in enumerate(queued_exports, start=1):
            key = (id, export["id"])
            render_context.cancel = ctrl["cancel"]
            base_pct = 68 + int(((idx_q - 1) / max(1, total_q)) * 28)
            hook_label = (export["moment"].get("on_screen_hook") or export["moment"].get("hook") or f"Clip {idx_q}")[:34]
            try:
                check_render_cancelled()
                with lock:
                    latest = get(id)
                    entry = next((e for e in latest["exports"] if e["id"] == export["id"]), None)
                    if entry:
                        entry.update(
                            progress_pct=38,
                            progress_stage=f"Rendering ({idx_q}/{total_q}) · {hook_label}...",
                        )
                    latest.update(
                        state="rendering",
                        progress_pct=base_pct + 4,
                        progress_stage=f"Rendering clip {idx_q} of {total_q} · {hook_label}...",
                    )
                    save(latest)
                    src_snap = dict(latest)

                folder = root / id / export["id"]
                warnings = render_pair(src_snap, export["moment"], folder, export["captions"])
                rendered_v = [v for v in (export["moment"].get("rendered_variants") or []) if (folder / f"{v}.mp4").is_file()]
                if rendered_v:
                    export["variants"] = rendered_v
                me_done = export["moment"].get("mini_edit_result")
                if me_done:
                    export["mini_edit"] = me_done

                auto_clip_id = None
                if auto_send:
                    with lock:
                        latest = get(id)
                        entry = next((e for e in latest["exports"] if e["id"] == export["id"]), None)
                        if entry:
                            entry.update(progress_pct=88, progress_stage="Sending to Video Library...")
                        save(latest)
                    pref_variant = (export.get("variants") or ["crop"])[0]
                    out_mp4 = folder / f"{pref_variant}.mp4"
                    if not out_mp4.is_file():
                        alt = "fit" if pref_variant == "crop" else "crop"
                        if (folder / f"{alt}.mp4").is_file():
                            pref_variant = alt
                            out_mp4 = folder / f"{alt}.mp4"
                    if out_mp4.is_file():
                        prov = {
                            "source_id": id,
                            "moment_id": export["moment"]["id"],
                            "export_id": export["id"],
                            "variant": pref_variant,
                            "prompt_query": co_result["prompt"],
                            "co_director_label": co_result["co_director_label"],
                        }
                        if owner_uid:
                            prov["owner_user_id"] = owner_uid
                        if export.get("campaign"):
                            prov["campaign"] = export["campaign"]
                        if export.get("mini_edit"):
                            prov["mini_edit"] = export["mini_edit"]
                            pre_me = folder / f"{pref_variant}-pre-miniedit.mp4"
                            if pre_me.is_file():
                                prov["pre_miniedit_path"] = str(pre_me)
                        try:
                            auto_clip_id = import_export(
                                out_mp4,
                                export["moment"].get("hook") or export["moment"].get("title") or src_snap.get("filename", "Clip"),
                                src_snap.get("filename", "video.mp4"),
                                send_platforms,
                                prov,
                            )
                            if auto_clip_id:
                                sent_ids.append(auto_clip_id)
                        except ValueError:
                            auto_clip_id = None

                with lock:
                    check_render_cancelled()
                    latest = get(id)
                    entry = next((e for e in latest["exports"] if e["id"] == export["id"]), None)
                    if src_snap.get("facecam") and not latest.get("facecam"):
                        latest["facecam"] = src_snap["facecam"]
                    if entry:
                        if export.get("mini_edit"):
                            entry["mini_edit"] = export["mini_edit"]
                        entry["variants"] = export.get("variants") or entry.get("variants") or ["crop"]
                        entry.update(state="ready", warnings=warnings, progress_pct=100, progress_stage="Done")
                        if auto_clip_id:
                            entry["sent_clip_id"] = auto_clip_id
                            entry["review_archived_at"] = datetime.now(timezone.utc).isoformat()
                            entry.setdefault("library_receipts", []).append({
                                "clip_id": auto_clip_id,
                                "variant": (export.get("variants") or ["crop"])[0],
                                "added_at": entry["review_archived_at"],
                            })
                    save(latest)
                rendered_ok += 1
            except RenderCancelled:
                with lock:
                    latest = get(id)
                    entry = next((e for e in latest["exports"] if e["id"] == export["id"]), None)
                    if entry:
                        entry.update(state="cancelled", error="", progress_pct=0, progress_stage="Cancelled")
                    save(latest)
            except Exception as exc:
                with lock:
                    latest = get(id)
                    entry = next((e for e in latest["exports"] if e["id"] == export["id"]), None)
                    if entry:
                        entry.update(
                            state="error",
                            error=str(exc)[:800],
                            progress_pct=0,
                            progress_stage="Render failed",
                        )
                    save(latest)
            finally:
                render_context.cancel = None
                with lock:
                    active_renders.pop(key, None)

        with lock:
            latest = get(id)
            if isinstance(latest.get("last_prompt_run"), dict):
                latest["last_prompt_run"]["sent_clip_ids"] = sent_ids
                latest["last_prompt_run"]["rendered_count"] = rendered_ok
            lib_note = f" ({len(sent_ids)} sent to Library)" if sent_ids else ""
            latest.update(
                state="ready",
                error="",
                progress_pct=100,
                progress_stage=f"Done · {rendered_ok}/{total_q} prompt clip(s) rendered{lib_note}",
            )
            save(latest)

    @app.post("/api/studio/<id>/prompt-clips")
    def prompt_generate_clips(id):
        """Prompt-to-Clips Co-Director endpoint: Groq + Gemini find matching sections, build video-adapted hooks, and render clips."""
        if vault is None:
            raise ValueError("AI is not enabled in this server configuration.")
        from groq_ai import get_ai_settings
        ai_st = get_ai_settings(vault)
        if not ai_st.get("groq_configured") and not ai_st.get("gemini_configured"):
            raise ValueError("Configure Groq or Gemini API keys in Settings first.")

        body = request.get_json(silent=True) or {}
        user_prompt = " ".join(str(body.get("prompt") or "").split()).strip()[:500]
        if len(user_prompt) < 3:
            raise ValueError("Describe the type of clip you want (at least a few words).")
        try:
            clip_count = max(1, min(4, int(body.get("clip_count") or 3)))
        except (TypeError, ValueError):
            clip_count = 3
        auto_render = body.get("auto_render", True) is not False
        auto_send = body.get("auto_send_to_library", True) is not False
        # Credit gate: the app sends its remaining clip credits (omitted for unlimited plans).
        # Never render more clips than the account can afford.
        if auto_render and body.get("credits_remaining") is not None:
            try:
                credits = int(body.get("credits_remaining"))
            except (TypeError, ValueError):
                credits = 0
            if credits <= 0:
                return jsonify(ok=False, error="Free tier usage has reached its limit. Watch an ad to generate more clips.", code="no_credits"), 402
            clip_count = min(clip_count, credits)

        with lock:
            source = get(id)
            require_idle(source)
            if not source.get("info"):
                raise ValueError("Inspect the video first.")
            if auto_render and shutil.disk_usage(data).free < EXPORT_RESERVE_BYTES:
                raise ValueError("Free at least 250 MB before rendering clips.")
            send_platforms = (
                body.get("platforms")
                if isinstance(body.get("platforms"), list)
                else store.settings().get("platforms", ["youtube", "instagram"])
            )
            both_active = bool(ai_st.get("groq_configured") and ai_st.get("gemini_configured"))
            label = "Gemini × Groq Co-Director" if both_active else ai_st.get("active_label", "AI")
            source.update(
                state="automatic",
                error="",
                progress_pct=14,
                progress_stage=f"{label} reading your prompt & inspecting video...",
            )
            save(source)

        body_opts = dict(body)
        plan_tier = str(body.get("plan_id") or request.headers.get("X-Cutvelo-Plan") or "").strip().lower()

        def _run_with_plan():
            import ai_safety
            with ai_safety.plan_context(plan_tier):
                prompt_clips_work(
                    id,
                    user_prompt=user_prompt,
                    clip_count=clip_count,
                    auto_render=auto_render,
                    auto_send=auto_send,
                    body_opts=body_opts,
                    send_platforms=send_platforms,
                )

        executor.submit(task, id, _run_with_plan)
        return jsonify(
            ok=True,
            clip_count=clip_count,
            auto_render=auto_render,
            co_director="gemini_groq" if (ai_st.get("groq_configured") and ai_st.get("gemini_configured")) else "single_ai",
        ), 202

    @app.post("/api/studio/<id>/transcript")
    def import_transcript(id):
        from transcript_quality import merge_srt_preserving_words
        with lock:
            source=get(id);require_idle(source)
            if not source.get("info"): raise ValueError("Inspect the video first.")
            cues=parse_srt(str((request.get_json(silent=True) or {}).get("srt","")),source["info"]["duration"])
            cues=merge_srt_preserving_words(cues, source.get("cues"))
            apply_cues(id,cues,"Imported SRT",preserve_kept=True)
        return jsonify(ok=True)

    @app.post('/api/studio/<id>/moments/remove-rejected')
    def remove_rejected_moments(id):
        with lock:
            source=get(id);require_idle(source)
            rejected=[m for m in source['moments'] if m.get('feedback')=='reject']
            if rejected:
                source.setdefault('removed_rejected_moments',[]).extend(rejected)
                source['moments']=[m for m in source['moments'] if m.get('feedback')!='reject']
                save(source)
        return jsonify(ok=True,removed=len(rejected))

    @app.post('/api/studio/<id>/suggest')
    def refresh_suggestions(id):
        with lock:
            source=get(id);require_idle(source)
            body=request.get_json(silent=True) or {}
            approach=body.get('approach',source.get('editing_approach','tight'))
            if approach not in ('tight','balanced','loop','campaign'):raise ValueError('Choose a valid clipping approach.')
            source['editing_approach']=approach
            if not source.get('cues'):raise ValueError('Transcribe or import an SRT first.')
            if source.get('campaign'):source['campaign']=campaign_plan(app.config['CAMPAIGNS'],source['campaign']['id'])
            automatic_ids={e['moment']['id'] for e in source.get('exports',[]) if e.get('automatic')}
            reviewed=[m for m in source['moments'] if m.get('feedback') in ('keep','reject') or m['id'] in automatic_ids]
            energy=ensure_energy(source)
            cues_snap=list(source['cues'])
            dur_snap=source['info']['duration']
            camp_snap=source.get('campaign')
            fname_snap=source.get('filename','')
            excl_snap=reviewed+source.get('removed_rejected_moments',[])
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(campaign=camp_snap, filename=fname_snap)
        except Exception:
            scout_refs = {'query': '', 'items': [], 'playbook': {}, 'prompt_block': ''}
        fresh=suggest(cues_snap,dur_snap,camp_snap,approach,excluded=excl_snap,source_context=fname_snap,audio_energy=energy,scout_refs=scout_refs)
        playbook = scout_refs.get('playbook') or {}
        ref_summary = {
            'version': int(scout_refs.get('version') or 3),
            'query': scout_refs.get('query', ''),
            'count': len(scout_refs.get('items') or []),
            'summary': playbook.get('summary') or '',
            'playbook': playbook,
            'items': (scout_refs.get('items') or [])[:8],
        }
        with lock:
            source=get(id);require_idle(source)
            bank=sound_catalog()
            for m in fresh:m['sfx']=suggest_events(source['cues'],m,bank,source.get('campaign'))
            automatic_ids={e['moment']['id'] for e in source.get('exports',[]) if e.get('automatic')}
            reviewed=[m for m in source['moments'] if m.get('feedback') in ('keep','reject') or m['id'] in automatic_ids]
            fresh=[m for m in fresh if all(max(0,min(m['end'],r['end'])-max(m['start'],r['start']))/min(m['end']-m['start'],r['end']-r['start'])<.25 for r in reviewed+source.get('removed_rejected_moments',[]))]
            source.setdefault('moment_history',[]).append(source['moments'])
            source['moments']=reviewed+fresh
            if ref_summary['count']:
                source['scout_references'] = ref_summary
            save(source)
        ref_note = f" ({ref_summary['summary']})" if ref_summary['summary'] else ''
        return jsonify(ok=True,added=len(fresh),scout_references=ref_summary,message=f'{len(fresh)} new story-arc suggestions{ref_note}. Kept/rejected moments and exports are preserved.' if fresh else 'No new suitable moments found: check campaign relevance and complete speech boundaries, or select a moment manually.')

    @app.post('/api/studio/<id>/suggest-ai')
    def refresh_suggestions_ai(id):
        if vault is None:
            raise ValueError('AI is not enabled in this server configuration.')
        with lock:
            source = get(id); require_idle(source)
            if not source.get('cues'):
                raise ValueError('Transcribe or import an SRT first.')
            if source.get('campaign'):
                source['campaign'] = campaign_plan(app.config['CAMPAIGNS'], source['campaign']['id'])
            automatic_ids = {e['moment']['id'] for e in source.get('exports', []) if e.get('automatic')}
            reviewed = [m for m in source['moments'] if m.get('feedback') in ('keep', 'reject') or m['id'] in automatic_ids]
            cues = list(source['cues'])
            duration = source['info']['duration']
            campaign = source.get('campaign')
            filename = source.get('filename', '')
            excluded = reviewed + source.get('removed_rejected_moments', [])
            try:
                energy = ensure_energy(source)
            except Exception:
                energy = None
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(campaign=campaign, filename=filename)
        except Exception:
            scout_refs = {'query': '', 'items': [], 'playbook': {}, 'prompt_block': ''}
        from groq_ai import suggest_moments_unified, get_ai_settings
        fresh = suggest_moments_unified(vault, cues, duration, campaign=campaign, excluded=excluded, filename=filename, scout_refs=scout_refs, audio_energy=energy)
        ai_label = get_ai_settings(vault).get("active_label", "AI")
        playbook = scout_refs.get('playbook') or {}
        ref_summary = {
            'version': int(scout_refs.get('version') or 3),
            'query': scout_refs.get('query', ''),
            'count': len(scout_refs.get('items') or []),
            'summary': playbook.get('summary') or '',
            'playbook': playbook,
            'items': (scout_refs.get('items') or [])[:8],
        }
        with lock:
            source = get(id); require_idle(source)
            bank = sound_catalog()
            for m in fresh:
                m['sfx'] = suggest_events(source['cues'], m, bank, source.get('campaign'))
            automatic_ids = {e['moment']['id'] for e in source.get('exports', []) if e.get('automatic')}
            reviewed = [m for m in source['moments'] if m.get('feedback') in ('keep', 'reject') or m['id'] in automatic_ids]
            source.setdefault('moment_history', []).append(source['moments'])
            source['moments'] = reviewed + fresh
            source['scout_references'] = ref_summary
            save(source)
        ref_note = f" (Scout v3: {ref_summary['summary']})" if ref_summary['summary'] else (f" (scouted {ref_summary['count']} viral references & avoided duplicates)" if ref_summary['count'] else '')
        return jsonify(ok=True, added=len(fresh), scout_references=ref_summary, message=f'{len(fresh)} new {ai_label} meaning-first picks{ref_note}.')

    @app.get("/api/studio/<id>/transcript")
    def read_transcript(id):
        return jsonify(srt=srt_text(get(id).get("cues",[])))

    @app.post("/api/studio/<id>/transcribe")
    def transcribe(id):
        from local_transcription import transcription_available
        from groq_ai import get_ai_settings
        ai_st = get_ai_settings(vault) if vault else {}
        has_groq_whisper = bool(ai_st.get("groq_configured") and ai_st.get("groq_whisper_enabled"))
        with lock:
            source=get(id);require_idle(source)
            if not source.get("info",{}).get("audio"): raise ValueError("This source has no audio. Add moments manually.")
            if not transcription_available(shutil.which("voyager")) and not has_groq_whisper:
                raise ValueError("Transcription is unavailable. Save a Groq API key in AI Settings or import an SRT.")
            source.update(state="transcribing",error="",progress_pct=20,progress_stage="Transcribing audio...");save(source)
        executor.submit(task,id,lambda:transcribe_work(id));return jsonify(ok=True),202

    @app.post("/api/studio/<id>/moments")
    def save_moment(id):
        with lock:
            source=get(id);require_idle(source)
            if not source.get("info"): raise ValueError("Inspect the source first.")
            body=request.get_json(silent=True) or {};moment=validate_moment(body,source["info"]["duration"])
            existing=next((m for m in source["moments"] if m["id"]==body.get("id")),None)
            if body.get("id") and not existing: abort(404)
            if existing:
                prev_angle = existing.get("selected_hook_angle")
                prev_co = existing.get("cold_open")
                existing.update(moment)
                new_angle = moment.get("selected_hook_angle")
                if new_angle and existing.get("hook_options") and new_angle != prev_angle:
                    from story_moments import apply_selected_hook_angle
                    synced = apply_selected_hook_angle(
                        existing,
                        new_angle,
                        sfx_style=((prev_co or {}).get("sfx_style") if isinstance(prev_co, dict) else "whoosh_snap"),
                    )
                    if synced:
                        caller_co = moment.get("cold_open")
                        existing.update(synced)
                        if caller_co is not None and caller_co != prev_co:
                            existing["cold_open"] = caller_co
                for key in ('predicted_watch_ratio','model_platform','model_window'):
                    existing.pop(key,None)
            else:
                moment.update(id=uuid.uuid4().hex,reason="Manually selected",rank=None)
                if source.get("cues"):
                    try:
                        from story_moments import normalize_hook_options
                        hb = normalize_hook_options(None, source["cues"], moment["start"], moment["end"], fallback_hook=moment.get("hook", ""))
                        moment.update(hb)
                    except Exception:
                        pass
                source["moments"].append(moment)
            save(source)
        return jsonify(ok=True)

    @app.post("/api/studio/<id>/moments/<moment_id>/delete")
    def delete_moment(id, moment_id):
        with lock:
            source = get(id)
            before = len(source.get("moments", []))
            source["moments"] = [m for m in source.get("moments", []) if m.get("id") != moment_id]
            if len(source["moments"]) == before:
                abort(404)
            save(source)
        return jsonify(ok=True)

    @app.post("/api/studio/<id>/auto-reframe")
    def auto_reframe_route(id):
        with lock:
            source = get(id)
            if not source.get("info"):
                raise ValueError("Inspect the source first.")
            video_path = source["video"]
            duration = source["info"]["duration"]
        body = request.get_json(silent=True) or {}
        try:
            start = max(0.0, min(duration, float(body.get("start", 0))))
            end = max(start + 0.5, min(duration, float(body.get("end", duration))))
        except (TypeError, ValueError):
            raise ValueError("Provide valid start and end times.") from None
        from auto_reframe import analyze_crop
        fm = str(body.get("framing_mode") or "auto").strip().lower()
        if fm not in ("auto", "vlog_action", "podcast_hybrid", "fit", "crop"):
            fm = "auto"
        result = analyze_crop(video_path, start, end, allow_hybrid_wide=(fm in ("auto", "vlog_action", "podcast_hybrid")), framing_mode=fm)
        return jsonify(ok=True, **result)

    @app.get("/api/studio/<id>/mini-edit/analyze")
    def studio_mini_edit_analyze(id):
        from mini_edit import MINI_EDIT_STYLES, TRANSITION_PRESETS, detect_clip_hook_drop, detect_song_drop
        source = get(id)
        moment_id = (request.args.get("moment_id") or "").strip()
        moment = next((m for m in source.get("moments", []) if m.get("id") == moment_id), None)
        if not moment:
            raise ValueError("Select a kept moment first.")
        clip_start = float(moment.get("start", 0.0))
        clip_dur = max(3.0, float(moment.get("end", clip_start + 12.0)) - clip_start)
        hook_det = detect_clip_hook_drop(
            source["video"],
            cues=source.get("cues"),
            clip_start=clip_start,
            clip_duration=clip_dur,
        )
        track_id = (request.args.get("track_id") or "").strip()
        song_info = None
        if track_id:
            from background_music import get_track
            track = get_track(data, track_id)
            if track and track.get("path") and Path(track["path"]).is_file():
                song_info = detect_song_drop(track["path"])
                song_info["track_id"] = track["id"]
                song_info["track_title"] = track["title"]
        return jsonify(
            ok=True,
            duration=hook_det["duration"],
            suggested_drop_time=hook_det["drop_time"],
            drop_reason=hook_det["reason"],
            song=song_info,
            presets=MINI_EDIT_STYLES,
            transition_presets=TRANSITION_PRESETS,
        )

    @app.post("/api/studio/<id>/render")
    def render(id):
        with lock:
            source=get(id);require_idle(source);body=request.get_json(silent=True) or {}
            if source.get('campaign'):source['campaign']=campaign_plan(app.config['CAMPAIGNS'],source['campaign']['id'])
            moment=next((m for m in source["moments"] if m["id"]==body.get("moment_id")),None)
            if not moment or moment.get("feedback") != "keep": raise ValueError("Save this moment with Keep before rendering.")
            if body.get('editorial_review') is not True:raise ValueError('Watch the complete cut and confirm: engaging opening, funny or active action moment, and a clean ending before exporting.')
            raw_me = body.get('mini_edit') if isinstance(body.get('mini_edit'), dict) else None
            recipe = moment.get('render_recipe') if isinstance(moment.get('render_recipe'), dict) else {}
            if raw_me is None and recipe.get('mini_edit_enabled') and not music_block_reason(source.get('campaign')):
                raw_me = {'enabled': True, 'style': str(recipe.get('mini_edit_style') or 'beat_drop')}
            me_enabled = bool(raw_me and raw_me.get('enabled'))
            with_captions=False if (me_enabled and raw_me.get('pure_no_captions')) else (body.get("captions",True) is not False)
            editorial_review={'confirmed_at':datetime.now(timezone.utc).isoformat(),'criteria':'Engaging opening, funny or active action moment, clean ending','kind':'owner_review'}
            caption_style=body.get('caption_style','clean_reveal')
            if caption_style not in ALL_STYLES:raise ValueError('Choose a valid caption style.')
            check_campaign(source.get('campaign'),moment,with_captions)
            plan=source.get('campaign')
            topic_warn = None
            if plan and plan.get('topics'):
                speech=' '.join(c['text'] for c in source.get('cues',[]) if c['start']<moment['end'] and c['end']>moment['start'])
                if not topic_match(speech,plan) and not topic_match(source.get('filename',''),plan):
                    topic_warn = 'Speech did not literally mention campaign keywords (allowed — double-check clip fits the brief).'
            if with_captions and not source.get("cues"): raise ValueError("Transcribe or import an SRT first, or turn captions off.")
            if shutil.disk_usage(data).free < EXPORT_RESERVE_BYTES: raise ValueError("Free at least 250 MB before rendering.")
            export={"id":uuid.uuid4().hex,"state":"rendering","moment":dict(moment),"variants":["crop","fit"],"captions":with_captions,"editorial_review":editorial_review,"warnings":([topic_warn] if topic_warn else []),"engagement_features":features(moment,source.get('cues',[])),"engagement_feature_kind":"transcript" if source.get('cues') else "metadata_only"}
            # Auto-snap start/end once to avoid slicing mid-word across a subtitle cue (without cascading).
            if source.get("cues"):
                cues_sorted = sorted(source["cues"], key=lambda c: float(c.get("start", 0.0)))
                src_dur = float(source["info"].get("duration") or export["moment"]["end"])
                max_allowed = float((plan or {}).get("max_seconds") or 60.0)
                s_t = float(export["moment"]["start"])
                e_t = float(export["moment"]["end"])
                for idx_c, c in enumerate(cues_sorted):
                    cs, ce = float(c.get("start", 0.0)), float(c.get("end", 0.0))
                    if cs < s_t < ce and (s_t - cs) <= 0.65:
                        prev_end = float(cues_sorted[idx_c - 1].get("end", 0.0)) if idx_c > 0 else 0.0
                        cand_s = max(prev_end, max(0.0, round(cs - 0.04, 3)))
                        if e_t - cand_s <= max_allowed:
                            s_t = cand_s
                        break
                for idx_c, c in enumerate(cues_sorted):
                    cs, ce = float(c.get("start", 0.0)), float(c.get("end", 0.0))
                    if cs < e_t < ce and (ce - e_t) <= 0.85:
                        next_start = float(cues_sorted[idx_c + 1].get("start", src_dur)) if idx_c + 1 < len(cues_sorted) else src_dur
                        cand_e = min(next_start, min(src_dur, round(ce + 0.08, 3)))
                        if cand_e - s_t <= max_allowed:
                            e_t = cand_e
                        break
                export["moment"]["start"] = s_t
                export["moment"]["end"] = e_t
            fc_corner = str(body.get('facecam_corner') or export['moment'].get('facecam_corner') or 'auto').strip().lower()
            if fc_corner in ('auto', 'top-left', 'top-right', 'bottom-left', 'bottom-right', 'off'):
                export['moment']['facecam_corner'] = fc_corner
                if fc_corner == 'off':
                    export['moment']['streamer_split'] = False
                elif fc_corner != 'auto':
                    export['moment']['streamer_split'] = True
            if 'auto_reframe' in body:
                export['moment']['auto_reframe']=bool(body.get('auto_reframe'))
            export['moment']['trim_silence']=bool(body.get('trim_silence'))
            export['moment']['caption_style']=reserve_caption_style(store) if with_captions else caption_style
            policy=zoom_policy(source)
            from render_enhancements import settings as enhancement_settings
            low_ram = _is_low_ram_cloud()
            export['fps'] = 30 if (low_ram or int(body.get('fps') or 60) < 60) else 60
            export['moment']['fps'] = export['fps']
            export['moment']['finishing']=enhancement_settings({**body, 'fps': export['fps']},source.get('campaign'),default_smart_hdr=not low_ram)
            requested_zooms=body.get('zoom_cuts',policy['default_on']) is True
            if not requested_zooms and not policy['default_on']:export['moment']['zoom_note']=policy['reason']
            snapped_moment = export['moment']
            snapped_dur = snapped_moment['end'] - snapped_moment['start']
            if me_enabled:
                from mini_edit import detect_clip_hook_drop, VALID_STYLE_IDS
                me_style = str(raw_me.get('style') or 'beat_drop').strip().lower()
                if me_style not in VALID_STYLE_IDS:
                    me_style = 'beat_drop'
                me_drop = raw_me.get('drop_time')
                if me_drop is None or str(me_drop).strip() == '':
                    me_drop = detect_clip_hook_drop(source['video'], cues=source.get('cues'), clip_start=snapped_moment['start'], clip_duration=snapped_dur)['drop_time']
                else:
                    try:
                        me_drop = float(me_drop)
                    except (TypeError, ValueError):
                        raise ValueError('Enter a valid Mini-Edit drop time in seconds.') from None
                me_track_id = str(raw_me.get('track_id') or '').strip() or None
                if me_track_id and music_block_reason(source.get('campaign')):
                    me_track_id = None
                me_cfg = {
                    'enabled': True,
                    'style': me_style,
                    'transition_preset': str(raw_me.get('transition_preset') or 'auto').strip().lower(),
                    'drop_time': round(me_drop, 2),
                    'track_id': me_track_id,
                    'song_drop_sec': raw_me.get('song_drop_sec'),
                    'song_mode': 'drop_only' if raw_me.get('song_mode') == 'drop_only' else 'buildup',
                    'edit_music_volume': raw_me.get('edit_music_volume', 85),
                    'edit_clip_volume': raw_me.get('edit_clip_volume', 35),
                    'hook_music_volume': raw_me.get('hook_music_volume'),
                    'isolate_vocals': raw_me.get('isolate_vocals'),
                    'hook_caption': str(raw_me.get('hook_caption') or '').strip()[:96],
                    'hook_caption_duration': raw_me.get('hook_caption_duration'),
                    'hide_captions_after_drop': raw_me.get('hide_captions_after_drop', True) is not False,
                    'pure_no_captions': bool(raw_me.get('pure_no_captions')),
                    'impact_text': str(raw_me.get('impact_text') or '').strip()[:32],
                }
                export['moment']['mini_edit'] = me_cfg
                export['mini_edit'] = me_cfg
            music=source.get('music')
            blocked_music=music_block_reason(source.get('campaign'))
            if music and blocked_music:
                export['moment']['music_note']='Song automatically skipped. '+blocked_music
                music=None
            if music:
                if music['duration']-music['offset']<snapped_dur:raise ValueError('The song ends before this cut. Choose an earlier song offset or a longer track.')
                export['moment']['music']=dict(music)
            beats=relative_beats(music,snapped_dur) if music else None
            export['moment']['zoom_cuts']=plan_zoom_cuts(source.get('cues',[]),snapped_moment,source.get('campaign'),beats=beats) if requested_zooms else []
            if music and requested_zooms and not export['moment']['zoom_cuts'] and zoom_allowed(source.get('campaign')):
                export['moment']['music_note']='No suitable emphasis point with a nearby detected song beat. Zoom cuts skipped; music continues without forced zooms.' 
            export['moment']['zoom_blocked']=not zoom_allowed(source.get('campaign'))
            export['moment']['zoom_block_reason']=zoom_block_reason(source.get('campaign'))
            export['moment']['sfx']=validate_events(moment.get('sfx',[]) if body.get('sound_effects') is True else [],snapped_dur,sound_catalog(),source.get('campaign'))
            req_framing = str(body.get('framing_mode') or 'auto').strip().lower()
            if req_framing not in ('auto', 'vlog_action', 'podcast_hybrid', 'fit', 'crop'):
                req_framing = 'auto'
            export['moment']['framing_mode'] = req_framing
            req_cap_density = str(body.get('caption_density') or 'full').strip().lower()
            if req_cap_density not in ('full', 'keywords'):
                req_cap_density = 'full'
            export['moment']['caption_density'] = req_cap_density

            if source.get('campaign'):
                export['campaign']=source['campaign']
                export['variants']=['fit'] if source['campaign']['layout']=='fit' else ['crop','fit']
            auto_send = bool(body.get('auto_send_to_library'))
            if req_framing == 'fit':
                export['moment']['render_variant'] = 'fit'
                export['variants'] = ['fit']
            elif req_framing in ('crop', 'podcast_hybrid', 'vlog_action') and (not source.get('campaign') or source['campaign'].get('layout') != 'fit'):
                export['moment']['render_variant'] = 'crop'
                export['variants'] = ['crop']
            elif (low_ram or (os.name != 'nt' and (os.environ.get('RENDER') or os.environ.get('RELAY_CLOUD_TOKEN')) and auto_send)) and (not source.get('campaign') or source['campaign'].get('layout') != 'fit'):
                # Leave render_variant unset in 'auto' mode so render_pair can auto-pick 'fit' if burned-in edge text is detected.
                export['variants'] = ['crop', 'fit']
            if body.get('caption_style') in ALL_STYLES and body.get('explicit_caption_style'):
                export['moment']['caption_style'] = body['caption_style']
            send_platforms = body.get('platforms') if isinstance(body.get('platforms'), list) else store.settings().get('platforms', ['youtube', 'instagram'])
            export['progress_pct'] = 12
            export['progress_stage'] = 'Preparing vertical Short...'
            source["exports"].append(export);source.update(state="rendering",error="");save(source)
            key=(id,export['id']);control={'cancel':threading.Event(),'future':None};active_renders[key]=control
        def work():
            render_context.cancel=control['cancel']
            try:
                check_render_cancelled()
                folder=root/id/export["id"]
                with lock:
                    latest=get(id);entry=next(e for e in latest["exports"] if e["id"]==export["id"])
                    entry.update(progress_pct=42,progress_stage=("Rendering Short + Hook Mini-Edit..." if me_enabled else f"Rendering {export['fps']}fps Short..."));save(latest)
                warnings=render_pair(source,export['moment'],folder,with_captions)
                rendered_v = [v for v in (export['moment'].get('rendered_variants') or []) if (folder / f"{v}.mp4").is_file()]
                if rendered_v:
                    export['variants'] = rendered_v
                me_done = export['moment'].get('mini_edit_result')
                if me_done:
                    export['mini_edit'] = me_done
                auto_clip_id = None
                if auto_send:
                    with lock:
                        latest=get(id);entry=next(e for e in latest["exports"] if e["id"]==export["id"])
                        entry.update(progress_pct=88,progress_stage="Auto-dropping into Video Library...");save(latest)
                    pref_variant = (export.get('variants') or ['crop'])[0]
                    out_mp4 = folder / f"{pref_variant}.mp4"
                    if not out_mp4.is_file():
                        alt = 'fit' if pref_variant == 'crop' else 'crop'
                        if (folder / f"{alt}.mp4").is_file():
                            pref_variant = alt
                            out_mp4 = folder / f"{alt}.mp4"
                    if out_mp4.is_file():
                        prov = {'source_id': source['id'], 'moment_id': export['moment']['id'], 'export_id': export['id'], 'variant': pref_variant}
                        if source.get('owner_user_id'):
                            prov['owner_user_id'] = source['owner_user_id']
                        if export.get('campaign'):
                            prov['campaign'] = export['campaign']
                        if export.get('mini_edit'):
                            prov['mini_edit'] = export['mini_edit']
                            pre_me = folder / f"{pref_variant}-pre-miniedit.mp4"
                            if pre_me.is_file():
                                prov['pre_miniedit_path'] = str(pre_me)
                        auto_clip_id = import_export(out_mp4, export['moment'].get('hook') or export['moment'].get('title') or source['filename'], source['filename'], send_platforms, prov)
                with lock:
                    check_render_cancelled()
                    latest=get(id);entry=next(e for e in latest["exports"] if e["id"]==export["id"])
                    if source.get('facecam') and not latest.get('facecam'):
                        latest['facecam'] = source['facecam']
                    if export.get('mini_edit'):
                        entry['mini_edit'] = export['mini_edit']
                    entry['variants'] = export.get('variants') or entry.get('variants') or ['crop']
                    entry.update(state="ready",warnings=warnings,progress_pct=100,progress_stage="Done")
                    if auto_clip_id:
                        entry['sent_clip_id'] = auto_clip_id
                        entry['review_archived_at'] = datetime.now(timezone.utc).isoformat()
                        entry.setdefault('library_receipts',[]).append({'clip_id':auto_clip_id,'variant':(export.get('variants') or ['crop'])[0],'added_at':entry['review_archived_at']})
                    latest.update(state="ready",error="");save(latest)
            except RenderCancelled:
                with lock:
                    latest=get(id);entry=next(e for e in latest['exports'] if e['id']==export['id'])
                    entry.update(state='cancelled',error='',progress_pct=0,progress_stage='Cancelled');latest.update(state='ready',error='');save(latest)
            finally:
                render_context.cancel=None
                with lock:active_renders.pop(key,None)
        future=executor.submit(task,id,work)
        with lock:
            if key in active_renders:control['future']=future
        return jsonify(ok=True,export_id=export['id']),202

    @app.post('/api/studio/<id>/beat-sync')
    def render_beat_sync(id):
        """1-Tap Beat-Sync Montage (Edits-Only Mode): cuts shots chronologically on music beats."""
        from beat_sync import build_edits_only_montage
        from background_music import get_track
        with lock:
            source = get(id); require_idle(source)
            if not source.get('info') or not source['info'].get('duration'):
                raise ValueError('Inspect the video first before creating a Beat-Sync montage.')
            if shutil.disk_usage(data).free < EXPORT_RESERVE_BYTES:
                raise ValueError('Free at least 250 MB before rendering.')
            body = request.get_json(silent=True) or {}
            fps = 60 if int(body.get('fps') or 60) >= 60 else 30
            target_dur = float(body.get('duration') or 22.0)
            track_id = str(body.get('track_id') or '').strip()
            auto_send = body.get('auto_send_to_library', True) is not False
            send_platforms = body.get('platforms') if isinstance(body.get('platforms'), list) else store.settings().get('platforms', ['youtube', 'instagram'])
            music_path = None
            music_label = 'Source rhythm'
            if track_id:
                track_info = get_track(data, track_id)
                if not track_info or not track_info.get('path'):
                    raise ValueError('Selected music track was not found in your Offloaded Music Library.')
                music_path = track_info['path']
                music_label = track_info.get('title') or track_info.get('name') or Path(music_path).stem
            keep_src_audio = bool(body.get('keep_source_audio', not bool(music_path))) and bool(source['info'].get('audio'))
            export_id = uuid.uuid4().hex
            export = {
                'id': export_id,
                'state': 'rendering',
                'beat_sync': True,
                'mode': 'edits_only',
                'fps': fps,
                'track_id': track_id,
                'target_duration': target_dur,
                'keep_source_audio': keep_src_audio,
                'progress_pct': 8,
                'progress_stage': 'Starting Beat-Sync Edits-Only...',
                'variants': ['crop'],
                'moment': {
                    'id': uuid.uuid4().hex,
                    'start': 0.0,
                    'end': min(target_dur, float(source['info']['duration'])),
                    'hook': f"{Path(source.get('filename', 'Edit')).stem} — Beat-Sync Edit",
                    'title': f"Beat-Sync Edit ({music_label})",
                    'reason': 'Edits-Only chronological beat-synced montage',
                },
                'captions': False,
                'warnings': [],
            }
            if source.get('campaign'):
                export['campaign'] = source['campaign']
            source['exports'].append(export)
            source.update(state='rendering', error='')
            save(source)
            src_video = source['video']
            src_dur = float(source['info']['duration'])
            src_name = source.get('filename', 'video.mp4')
            src_camp = source.get('campaign')
            key = (id, export_id)
            control = {'cancel': threading.Event(), 'future': None}
            active_renders[key] = control

        def work():
            render_context.cancel = control['cancel']
            def on_prog(pct, stage):
                with lock:
                    latest = get(id)
                    entry = next((e for e in latest['exports'] if e['id'] == export_id), None)
                    if entry:
                        entry.update(progress_pct=int(pct), progress_stage=str(stage))
                        save(latest)

            try:
                check_render_cancelled()
                folder = root / id / export_id
                folder.mkdir(parents=True, exist_ok=True)
                out_mp4 = folder / 'crop.mp4'
                stats = build_edits_only_montage(
                    src_video,
                    src_dur,
                    out_mp4,
                    music_path=music_path,
                    fps=fps,
                    target_duration=target_dur,
                    keep_source_audio=keep_src_audio,
                    progress_cb=on_prog,
                    cancel_check=check_render_cancelled,
                )
                clip_id = None
                if auto_send and out_mp4.is_file():
                    check_render_cancelled()
                    on_prog(94, 'Dropping into Video Library...')
                    prov = {'source_id': id, 'moment_id': export['moment']['id'], 'export_id': export_id, 'variant': 'crop', 'beat_sync': True}
                    if src_camp:
                        prov['campaign'] = src_camp
                    clip_id = import_export(out_mp4, export['moment']['hook'], src_name, send_platforms, prov)
                with lock:
                    check_render_cancelled()
                    latest = get(id)
                    entry = next(e for e in latest['exports'] if e['id'] == export_id)
                    entry.update(state='ready', progress_pct=100, progress_stage='Done', beat_stats=stats)
                    if clip_id:
                        entry['sent_clip_id'] = clip_id
                        entry['review_archived_at'] = datetime.now(timezone.utc).isoformat()
                        entry.setdefault('library_receipts', []).append({'clip_id': clip_id, 'variant': 'crop', 'added_at': entry['review_archived_at']})
                    latest.update(state='ready', error='')
                    save(latest)
            except RenderCancelled:
                with lock:
                    latest = get(id)
                    entry = next((e for e in latest['exports'] if e['id'] == export_id), None)
                    if entry:
                        entry.update(state='cancelled', error='', progress_pct=0, progress_stage='Cancelled')
                    latest.update(state='ready', error='')
                    save(latest)
            finally:
                render_context.cancel = None
                with lock:
                    active_renders.pop(key, None)

        future = executor.submit(task, id, work)
        with lock:
            if key in active_renders:
                control['future'] = future
        return jsonify(ok=True, export_id=export_id), 202

    @app.post('/api/studio/<id>/exports/<export_id>/cancel')
    def cancel_export(id,export_id):
        with lock:
            source=get(id);entry=next((e for e in source['exports'] if e['id']==export_id),None)
            if not entry:abort(404)
            if entry['state'] not in ('rendering','cancelling'):return jsonify(ok=True,state=entry['state'])
            control=active_renders.get((id,export_id))
            if not control:raise ValueError('This render is not active in this CutVelo session. Refresh the page.')
            control['cancel'].set()
            future=control['future']
            if future is not None and future.cancel():
                entry['state']='cancelled';source.update(state='ready',error='');active_renders.pop((id,export_id),None)
            else:entry['state']='cancelling';source['state']='cancelling'
            save(source)
        return jsonify(ok=True,state=entry['state'])

    @app.post('/api/studio/<id>/exports/<export_id>/retry')
    def retry_export(id, export_id):
        with lock:
            source = get(id); require_idle(source)
            entry = next((e for e in source['exports'] if e['id'] == export_id), None)
            if not entry:
                abort(404)
            if entry['state'] not in ('error', 'interrupted', 'cancelled'):
                raise ValueError('Only failed, interrupted or cancelled exports can be retried.')
            if shutil.disk_usage(data).free < EXPORT_RESERVE_BYTES:
                raise ValueError('Free at least 250 MB before rendering.')
            folder = (root / id / export_id).resolve()
            if folder.exists():
                shutil.rmtree(folder, ignore_errors=True)
            entry.update(state='rendering', error='', warnings=[], progress_pct=10, progress_stage='Retrying render...')
            source.update(state='rendering', error='')
            save(source)
            snapshot = dict(source)
            moment_snap = dict(entry['moment'])
            with_captions = entry.get('captions', True)
            is_beat_sync = bool(entry.get('beat_sync'))
            bs_fps = 60 if int(entry.get('fps') or 60) >= 60 else 30
            bs_dur = float(entry.get('target_duration') or moment_snap.get('end') or 22.0)
            bs_track_id = str(entry.get('track_id') or '').strip()
            bs_keep_audio = bool(entry.get('keep_source_audio', not bool(bs_track_id))) and bool(snapshot.get('info', {}).get('audio'))
            key = (id, export_id)
            control = {'cancel': threading.Event(), 'future': None}
            active_renders[key] = control

        def work():
            render_context.cancel = control['cancel']
            try:
                if is_beat_sync:
                    from beat_sync import build_edits_only_montage
                    from background_music import get_track
                    music_path = None
                    if bs_track_id:
                        tinfo = get_track(data, bs_track_id)
                        if tinfo and tinfo.get('path'):
                            music_path = tinfo['path']
                    def on_prog(pct, stage):
                        with lock:
                            latest = get(id)
                            saved = next((e for e in latest['exports'] if e['id'] == export_id), None)
                            if saved:
                                saved.update(progress_pct=int(pct), progress_stage=str(stage))
                                save(latest)
                    out_dir = root / id / export_id
                    out_dir.mkdir(parents=True, exist_ok=True)
                    stats = build_edits_only_montage(
                        snapshot['video'],
                        float(snapshot['info']['duration']),
                        out_dir / 'crop.mp4',
                        music_path=music_path,
                        fps=bs_fps,
                        target_duration=bs_dur,
                        keep_source_audio=bs_keep_audio,
                        progress_cb=on_prog,
                        cancel_check=check_render_cancelled,
                    )
                    with lock:
                        latest = get(id)
                        saved = next(e for e in latest['exports'] if e['id'] == export_id)
                        saved.update(state='ready', error='', warnings=[], progress_pct=100, progress_stage='Done', beat_stats=stats)
                        latest.update(state='ready', error='')
                        save(latest)
                else:
                    out_dir = root / id / export_id
                    warnings = render_pair(snapshot, moment_snap, out_dir, with_captions)
                    rendered_v = [v for v in (moment_snap.get('rendered_variants') or []) if (out_dir / f"{v}.mp4").is_file()]
                    with lock:
                        latest = get(id)
                        saved = next(e for e in latest['exports'] if e['id'] == export_id)
                        if rendered_v:
                            saved['variants'] = rendered_v
                        saved.update(state='ready', error='', warnings=warnings, progress_pct=100, progress_stage='Done')
                        latest.update(state='ready', error='')
                        save(latest)
            except RenderCancelled:
                with lock:
                    latest = get(id)
                    saved = next(e for e in latest['exports'] if e['id'] == export_id)
                    saved.update(state='cancelled', error='', progress_pct=0, progress_stage='Cancelled')
                    latest.update(state='ready', error='')
                    save(latest)
            finally:
                render_context.cancel = None
                with lock:
                    active_renders.pop(key, None)

        future = executor.submit(task, id, work)
        with lock:
            if key in active_renders:
                control['future'] = future
        return jsonify(ok=True), 202

    @app.post('/api/studio/<id>/exports/<export_id>/delete')
    def delete_export(id,export_id):
        with lock:
            source=get(id);entry=next((e for e in source['exports'] if e['id']==export_id),None)
            if not entry:abort(404)
            if entry.get('automatic') and entry.get('automatic_decision')=='pending' and entry['state']=='ready':raise ValueError('Accept or Decline this automatic draft first. Decline preserves the decision history.')
            if entry['state'] in ('rendering','cancelling') or (id,export_id) in active_renders:raise ValueError('Cancel this render and wait for it to stop before deleting.')
            folder=(root/id/export_id).resolve();parent=(root/id).resolve()
            if not re.fullmatch(r'[a-f0-9]{32}',id) or not re.fullmatch(r'[a-f0-9]{32}',export_id) or folder.parent!=parent or not folder.is_relative_to(root.resolve()):
                raise ValueError('Unsafe export path; nothing was deleted.')
            if folder.exists():
                try:shutil.rmtree(folder)
                except OSError:raise ValueError('Close the export in other apps and try deleting again.') from None
            source['exports']=[e for e in source['exports'] if e['id']!=export_id];save(source)
        return jsonify(ok=True)

    def export_file(id,export_id,variant):
        source=get(id);export=next((e for e in source["exports"] if e["id"]==export_id),None)
        if not export or export["state"] != "ready" or variant not in ("crop","fit","captions"): abort(404)
        if variant!='captions' and variant not in export.get('variants',['crop','fit']):abort(404)
        return source,export,root/id/export_id/("captions.srt" if variant=="captions" else variant+".mp4")

    @app.get("/api/studio/<id>/exports/<export_id>/<variant>")
    def download_export(id,export_id,variant):
        _,_,path=export_file(id,export_id,variant)
        return send_file(path,mimetype="application/x-subrip" if variant=="captions" else "video/mp4",as_attachment=request.args.get("download")=="1",download_name=f"clip-{export_id[:8]}-{path.name}",conditional=True)

    @app.post('/api/studio/<id>/exports/<export_id>/<variant>/squidswift')
    def edit_in_squidswift(id,export_id,variant):
        if variant not in ('crop','fit'):abort(404)
        _,_,path=export_file(id,export_id,variant)
        exe=squidswift_executable()
        if not exe:raise ValueError('SquidSwift is not installed in its expected location. Install it for this Windows account first.')
        if not path.is_file():raise ValueError('The exported MP4 is missing. Render this moment again first.')
        # Only a validated CutVelo export goes to the documented media-file argument.
        # Do not use --insert: the owner controls their existing editor timeline.
        try:
            process=subprocess.Popen([str(exe),'--maximized',str(path.resolve())],cwd=exe.parent,
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except OSError:raise ValueError('SquidSwift could not be opened. Try its Desktop shortcut and then retry.') from None
        with lock:
            source=get(id)
            source.setdefault('editor_handoffs',[]).append({'editor':'SquidSwift','export_id':export_id,'variant':variant,
                'launched_at':datetime.now(timezone.utc).isoformat(),'pid':process.pid})
            save(source)
        return jsonify(ok=True,message='Sent to SquidSwift. Export your finished edit as a new MP4, then import it into CutVelo’s video library. Nothing was posted.')

    @app.post("/api/studio/<id>/exports/<export_id>/<variant>/send")
    def send_to_library(id,export_id,variant):
        if variant not in ("crop","fit"): abort(404)
        source,export,path=export_file(id,export_id,variant)
        if export.get('automatic') and export.get('automatic_decision')!='accepted':raise ValueError('Use Accept or Decline on this automatic draft before adding it to the library.')
        check_campaign(export.get('campaign'),export['moment'],export.get('captions',True),variant)
        provenance={'source_id':source['id'],'moment_id':export['moment']['id'],'export_id':export['id'],'variant':variant,'features':export.get('engagement_features') if export.get('engagement_feature_kind')=='transcript' else None}
        if export.get('campaign'):provenance['campaign']=export['campaign']
        if export.get('mini_edit'):
            provenance['mini_edit']=export['mini_edit']
            pre_me = path.parent / f"{variant}-pre-miniedit.mp4"
            if pre_me.is_file():
                provenance['pre_miniedit_path'] = str(pre_me)
        body=request.get_json(silent=True) or {}
        platforms=body['platforms'] if isinstance(body.get('platforms'),list) else store.settings().get('platforms',[])
        clip_id=import_export(path,export["moment"]["hook"],source["filename"],platforms,provenance)
        # Hide only after the library import succeeds. Preserve files and provenance.
        with lock:
            latest=get(id)
            saved=next(e for e in latest['exports'] if e['id']==export_id)
            saved['sent_clip_id']=clip_id
            saved['review_archived_at']=datetime.now(timezone.utc).isoformat()
            saved.setdefault('library_receipts',[]).append({'clip_id':clip_id,'variant':variant,'added_at':saved['review_archived_at']})
            save(latest)
        return jsonify(ok=True,id=clip_id)

    @app.post('/api/studio/<id>/exports/<export_id>/<variant>/results')
    def record_engagement(id,export_id,variant):
        if variant not in ('crop','fit'):abort(404)
        source,export,_=export_file(id,export_id,variant)
        body=request.get_json(silent=True) or {}
        engagement.record(source,export,variant,body)
        with lock:
            for saved in all_sources():
                changed=False
                for moment in saved['moments']:
                    if moment.get('model_platform')==body.get('platform') and moment.get('model_window')==body.get('window_hours',24):
                        for key in ('predicted_watch_ratio','model_platform','model_window'):
                            moment.pop(key,None)
                        changed=True
                if changed:save(saved)
        return jsonify(ok=True)

    @app.post('/api/studio/<id>/rank')
    def rank_engagement(id):
        body=request.get_json(silent=True) or {}
        if body.get('channel'):
            platform=body['channel'];window='day_7_to_9'
            model=app.config['POST_LAB'].model(platform)
        else:
            platform,window=lab_selection(body)
            model=engagement.model(platform,window)
        if not model or not model.get('active'):
            raise ValueError('No usable model yet. Record results and train; the model must beat the average baseline on held-out source videos.')
        with lock:
            source=get(id);require_idle(source)
            for moment in source['moments']:
                moment.update(predicted_watch_ratio=predict(model,features(moment,source.get('cues',[]))),model_platform=platform.split(':')[0],model_window=window,model_channel=body.get('channel'))
            source['moments'].sort(key=lambda m:m['predicted_watch_ratio'],reverse=True)
            save(source)
        return jsonify(ok=True)

    @app.get("/studio")
    def studio_page():
        return send_file(Path(__file__).parent / "static" / "index.html")

    from automatic_clipping import install as install_automatic_clipping
    install_automatic_clipping(app,store,data,{
        'get':get,'save':save,'lock':lock,'require_idle':require_idle,
        'root':root,'executor':executor,'render_context':render_context,
        'check_cancelled':check_render_cancelled,'run':lambda *a,**kw:run(*a,**kw),'normalized_cues':normalized_cues,
        'suggest':suggest,'features':features,'render_pair':lambda *args:render_pair(*args),
        'plan_zooms':plan_zoom_cuts,'import_export':import_export,
    })
