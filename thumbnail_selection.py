"""Local transcript-guided frame candidates, caption-gap awareness, quality ranking and reversible cover versions."""
import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from content import make_cover, frame_signature
from PIL import Image


def transcript_cues(clip, store, folder, vault=None):
    if clip.get("library_transcript"):
        return clip["library_transcript"], clip.get("library_transcript_origin", "Saved clip transcript")
    provenance = clip.get("studio_provenance") or {}
    if provenance.get("source_id"):
        with store.connect() as db:
            row = db.execute("SELECT body FROM studio WHERE id=?", (provenance["source_id"],)).fetchone()
        if row:
            source = json.loads(row["body"])
            export = next((e for e in source.get("exports", []) if e["id"] == provenance.get("export_id")), None)
            if export:
                start = float(export["moment"]["start"])
                end = float(export["moment"]["end"])
                cues = []
                for c in source.get("cues", []):
                    if c["end"] <= start or c["start"] >= end:
                        continue
                    c_words = c.get("words")
                    if c_words:
                        sliced_w = []
                        for w in c_words:
                            ws, we = float(w["start"]), float(w["end"])
                            ov = min(end, we) - max(start, ws)
                            w_span = max(0.02, we - ws)
                            w_mid = 0.5 * (ws + we)
                            if ov >= 0.03 and (ov / w_span >= 0.35 or (start <= w_mid <= end)):
                                sliced_w.append({
                                    "start": round(max(0.0, ws - start), 3),
                                    "end": round(min(end, we) - start, 3),
                                    "text": w["text"],
                                })
                        if sliced_w:
                            cues.append({
                                "start": sliced_w[0]["start"],
                                "end": sliced_w[-1]["end"],
                                "text": " ".join(x["text"] for x in sliced_w),
                                "words": sliced_w,
                            })
                    else:
                        cues.append({
                            "start": round(max(0.0, c["start"] - start), 3),
                            "end": round(min(end, c["end"]) - start, 3),
                            "text": c["text"],
                        })
                if cues:
                    return cues, "Saved Studio transcript"
    from transcript_quality import build_whisper_prompt
    prompt_hint = build_whisper_prompt(
        filename=(clip.get("metadata") or {}).get("youtube_title") or clip.get("filename", ""),
        campaign=provenance.get("campaign"),
    )
    target = folder / "transcript"
    if vault is not None:
        try:
            from groq_ai import transcribe_via_groq
            if transcribe_via_groq(vault, clip["video"], target, prompt_hint=prompt_hint):
                from studio import normalized_cues
                cues = normalized_cues(
                    json.loads((target / "transcript.json").read_text(encoding="utf-8-sig")),
                    clip["info"]["duration"],
                    keep_word_times=True,
                )
                if cues:
                    return cues, "Groq Whisper Turbo clip transcription"
        except Exception:
            pass
    from local_transcription import transcription_command

    cmd = transcription_command(
        clip["video"], target, data_dir=store.directory, voyager_path=shutil.which("voyager"), prompt_hint=prompt_hint
    )
    if not cmd:
        return [], "Local transcription unavailable; visual-quality fallback"
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=180, encoding="utf-8", errors="replace")
        if result.returncode:
            raise ValueError("Local transcription failed")
        from studio import normalized_cues

        cues = normalized_cues(
            json.loads((target / "transcript.json").read_text(encoding="utf-8-sig")),
            clip["info"]["duration"],
            keep_word_times=True,
        )
        return cues, "Local clip transcription"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return [], "Transcription unavailable; visual-quality fallback"


def caption_free_times(cues, duration):
    """Find timestamps in speech gaps where burned-in captions are absent so cover text never collides."""
    if not cues or duration <= 0.5:
        return []
    ordered = sorted(cues, key=lambda c: float(c.get("start", 0)))
    gaps = []
    # Leading gap before first cue
    first_start = float(ordered[0].get("start", 0))
    if first_start >= 0.25:
        gaps.append((first_start, round(max(0.08, first_start * 0.5), 3)))
    # Interior gaps between consecutive cues
    for a, b in zip(ordered, ordered[1:]):
        a_end = float(a.get("end", 0))
        b_start = float(b.get("start", 0))
        gap = b_start - a_end
        if gap >= 0.22:
            mid = round(a_end + gap * 0.5, 3)
            if 0.08 <= mid <= duration - 0.12:
                gaps.append((gap, mid))
    # Trailing gap after final cue
    last_end = float(ordered[-1].get("end", duration))
    if duration - last_end >= 0.25:
        gaps.append((duration - last_end, round(min(duration - 0.12, last_end + (duration - last_end) * 0.4), 3)))

    # Prefer wider, cleaner pauses across the clip, spaced >= 0.7s apart
    gaps.sort(key=lambda item: item[0], reverse=True)
    times = []
    for _, t in gaps:
        if all(abs(t - prev) > 0.7 for prev in times):
            times.append(t)
        if len(times) >= 8:
            break
    return times


def candidate_times(cues, duration):
    # Wording is a moment cue, not proof of facial expression or visual meaning.
    def score(c):
        text = c["text"]
        return (3 * bool(re.search(r"\b(why|what|wait|secret|never|finally|wrong|surprise)\b", text, re.I)) + int("?" in text), -c["start"])

    informative = [c for c in cues if len(c["text"].split()) >= 4]
    ordered = sorted(informative, key=score, reverse=True)
    times = []
    for c in ordered:
        at = min(duration - 0.15, max(0.1, (c["start"] + c["end"]) / 2))
        if all(abs(at - v) > 0.6 for v in times):
            times.append(round(at, 3))
        if len(times) >= 8:
            break
    if len(times) >= 3:
        return times[:12]
    for p in (0.12, 0.3, 0.5, 0.7, 0.85):
        at = round(duration * p, 3)
        if all(abs(at - v) > 0.6 for v in times):
            times.append(at)
    return times[:12]


def fresh_times(cues, duration, seen, prefer_caption_gaps=False):
    gap_times = caption_free_times(cues, duration) if prefer_caption_gaps else []
    base = gap_times + [t for t in candidate_times(cues, duration) if all(abs(t - g) > 0.4 for g in gap_times)]
    # Expand across the clip rather than rerendering the same deterministic anchors.
    pool = base + [round(duration * (i + 0.5) / 12, 3) for i in range(12)] + [round(duration * (i + 0.5) / 60, 3) for i in range(60)]
    result = []
    for t in pool:
        if 0.05 <= t < duration - 0.05 and all(abs(t - old) > 0.3 for old in seen + result):
            result.append(t)
    return result


def generate_thumbnail(clip, store, plain_override=None, reset_history=False, vault=None):
    folder = Path(clip["video"]).parent / ("thumbnail-" + uuid.uuid4().hex)
    folder.mkdir()
    cues, origin = transcript_cues(clip, store, folder, vault=vault)
    campaign = (clip.get("studio_provenance") or {}).get("campaign") or {}
    rules = "\n".join(campaign.get("rules", []))
    campaign_plain = campaign.get("layout") == "fit" or bool(
        re.search(r"\b(?:no|without|do not add) (?:text|overlays|graphics|filters)\b|\boriginal (?:frame|thumbnail) only\b", rules, re.I)
    )
    if campaign_plain:
        plain = True
    elif plain_override is not None:
        plain = bool(plain_override)
    else:
        plain = bool((clip.get("thumbnail_selection") or {}).get("plain", False))

    from title_suggestions import best_title, make_cover_headline, cover_hook_variants

    rec_title, rec_cover, computed_options = best_title(clip, cues)
    existing_cover = (clip.get("metadata") or {}).get("cover_text", "").strip()
    current_title = (clip.get("metadata") or {}).get("youtube_title", "").strip()
    hook_variants = cover_hook_variants(current_title or rec_title or existing_cover, cues, clip=clip)
    if plain:
        text = ""
    elif current_title and clip.get("title_options"):
        text = make_cover_headline(current_title, 56)
    elif existing_cover and len(existing_cover) >= 12 and clip.get("title_options"):
        text = make_cover_headline(existing_cover, 56)
    else:
        text = rec_cover or make_cover_headline(existing_cover, 56)

    history = [] if reset_history else list(clip.get("thumbnail_history", []))
    if not reset_history:
        for option in clip.get("thumbnail_options", []):
            history.append({"time": option["time"], "signature": option.get("signature")})
        if not history and clip.get("cover_time") is not None:
            history.append({"time": clip["cover_time"], "signature": None})
    for i, item in enumerate(history):
        if item.get("signature"):
            continue
        raw = folder / f"previous-{i}.jpg"
        try:
            result = subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", str(item["time"]), "-i", clip["video"], "-frames:v", "1", "-vf", "scale=540:-2", str(raw)],
                capture_output=True,
                timeout=45,
            )
            if result.returncode == 0 and raw.exists():
                with Image.open(raw) as image:
                    item["signature"] = frame_signature(image)
                raw.unlink(missing_ok=True)
        except (OSError, subprocess.TimeoutExpired):
            pass

    seen = [o["time"] for o in history]
    signatures = [o["signature"] for o in history if o.get("signature")]
    styles_ring = ("red_pill", "seam_bold", "neon_pop", "blur_header", "clean_split")
    prev_rec_layout = next((o.get("layout") for o in clip.get("thumbnail_options", []) if o.get("recommended")), None)
    if not reset_history and prev_rec_layout in styles_ring:
        start_idx = (styles_ring.index(prev_rec_layout) + 1) % len(styles_ring)
    else:
        start_idx = 0
    ordered_styles = [styles_ring[(start_idx + k) % len(styles_ring)] for k in range(len(styles_ring))]
    primary_layout = ordered_styles[0]

    # Detect 16:9 streamer facecam + crazy-moment audio spikes ONLY for streamers playing games.
    src_ctx = None
    facecam = None
    if not campaign_plain:
        try:
            from streamer_cover import resolve_source_context, detect_facecam, crazy_moment_times, make_streamer_cover_from_source, is_gaming_clip, clip_has_corner_facecam
            src_ctx = resolve_source_context(clip, store)
            if src_ctx and is_gaming_clip(clip, source_ctx=src_ctx, cues=cues):
                facecam = src_ctx.get("cached_facecam")
                if not facecam:
                    facecam = detect_facecam(src_ctx["video"], src_ctx["start"], src_ctx["end"], folder, source_duration=src_ctx.get("duration"))
                    if facecam and src_ctx.get("source_id") and hasattr(store, "connect"):
                        try:
                            with store.connect() as db:
                                row = db.execute("SELECT body FROM studio WHERE id=?", (src_ctx["source_id"],)).fetchone()
                                if row:
                                    sdata = json.loads(row["body"])
                                    sdata["facecam"] = facecam
                                    db.execute("UPDATE studio SET body=? WHERE id=?", (json.dumps(sdata), src_ctx["source_id"]))
                                    db.commit()
                        except Exception:
                            pass
                if facecam and not clip_has_corner_facecam(src_ctx["video"], src_ctx["start"], src_ctx["end"], facecam, folder):
                    facecam = None
                    src_ctx = None
            else:
                src_ctx = None
                facecam = None
        except Exception:
            src_ctx = None
            facecam = None

    crazy_times = crazy_moment_times(src_ctx, clip["info"]["duration"]) if src_ctx else []
    if not crazy_times and Path(clip.get("video") or "").is_file():
        try:
            from audio_energy import analyze_audio_energy
            eng = analyze_audio_energy(clip["video"])
            if eng and eng.get("peaks"):
                dur_lim = max(1.0, float(clip["info"].get("duration", 0) or 0) - 0.5)
                crazy_times = [
                    round(min(dur_lim, max(0.6, float(p["time"]))), 2)
                    for p in eng["peaks"][:6]
                ]
        except Exception:
            crazy_times = []
    prefer_gaps = clip.get("origin") == "clip-studio" and bool(cues) and not plain and not facecam
    base_times = fresh_times(cues, clip["info"]["duration"], seen, prefer_caption_gaps=prefer_gaps)
    if crazy_times:
        times = [t for t in crazy_times if all(abs(t - old) > 0.3 for old in seen)]
        times += [t for t in base_times if all(abs(t - c) > 0.4 for c in times)]
    else:
        times = base_times
    # Prefer frames well separated (>= 1.5s) from previously shown covers so clicking Auto thumbnail visibly jumps scenes.
    if seen and len(times) > 5:
        far_times = [t for t in times if all(abs(t - old) >= 1.5 for old in seen[-5:])]
        if len(far_times) >= 3:
            times = far_times + [t for t in times if t not in far_times]
    if len(times) < 3:
        seen = []
        signatures = []
        times = fresh_times(cues, clip["info"]["duration"], [], prefer_caption_gaps=prefer_gaps)
        if len(times) < 3:
            raise ValueError("No fresh set of distinct thumbnail moments remains. Previous thumbnails are preserved; choose an existing option or a frame manually.")

    auto_plain_banner = plain_override is None

    def _render_cover(target_dir, cand_times=None, sel_time=None, layout="red_pill", excl=None):
        if src_ctx and facecam:
            try:
                return make_streamer_cover_from_source(
                    src_ctx,
                    facecam,
                    target_dir,
                    text,
                    candidates=cand_times,
                    selected=sel_time,
                    layout=layout,
                    plain=plain,
                    excluded_signatures=excl,
                    hook_variants=hook_variants,
                )
            except Exception:
                pass
        return make_cover(
            clip["video"],
            target_dir,
            clip["info"],
            text,
            selected=sel_time,
            candidates=cand_times,
            plain=plain,
            excluded_signatures=excl,
            auto_plain_on_banner=auto_plain_banner,
        )

    at = _render_cover(folder, cand_times=times[:12], layout=primary_layout, excl=signatures)

    def signature(path):
        file = path / "frame-signature.txt"
        return file.read_text(encoding="utf-8").strip() if file.exists() else None

    first_signature = signature(folder)
    if first_signature:
        signatures.append(first_signature)
    method_desc = (
        "5 viral streamer+moment cover styles (Red Pill, Seam Bold, Neon Pop, Blur Header, Clean Split) from 16:9 source."
        if (src_ctx and facecam)
        else "Full-res frames ranked by sharpness, center focus, exposure and vibrancy" + (" (caption-gap aware)" if prefer_gaps else "") + "."
    )
    note = {
        "origin": origin,
        "selected_time": at,
        "text": text if not plain else "",
        "plain": plain,
        "layout": primary_layout if facecam else "standard",
        "streamer_facecam": facecam,
        "candidates": candidate_times(cues, clip["info"]["duration"]),
        "method": method_desc,
    }
    (folder / "selection.json").write_text(json.dumps(note, indent=2), encoding="utf-8")
    (folder / "CREDITS.md").write_text(
        "Frame: owner-supplied video. Font: local system Segoe UI Black / Arial Black / DejaVu Sans Bold. No generated people or external images. Owner remains responsible for source footage rights.\n",
        encoding="utf-8",
    )
    options = [{"id": uuid.uuid4().hex, "time": at, "text": text, "plain": plain, "layout": primary_layout if facecam else "standard", "path": str(folder / "cover.jpg"), "recommended": True, "signature": first_signature}]
    for t in times:
        if any(abs(t - o["time"]) < 0.3 for o in options):
            continue
        option_folder = folder / ("option-" + str(len(options)))
        option_folder.mkdir(exist_ok=True)
        opt_layout = ordered_styles[min(len(options), len(ordered_styles) - 1)]
        try:
            selected = _render_cover(option_folder, sel_time=t, layout=opt_layout, excl=signatures)
        except ValueError:
            continue
        new_signature = signature(option_folder)
        if new_signature:
            signatures.append(new_signature)
        options.append(
            {"id": uuid.uuid4().hex, "time": selected, "text": text, "plain": plain, "layout": opt_layout if facecam else "standard", "path": str(option_folder / "cover.jpg"), "recommended": False, "signature": new_signature}
        )
        if len(options) >= 5:
            break
    if len(options) < 3 and clip.get("thumbnail_options") and not reset_history:
        raise ValueError("Not enough fresh, visually distinct frames remain for three new thumbnails. Previous thumbnails are preserved; choose an existing option or a frame manually.")
    return {
        "library_transcript": cues,
        "library_transcript_origin": origin,
        "title_options": clip.get("title_options") or computed_options,
        "thumbnail_history": history,
        "cover": str(folder / "cover.jpg"),
        "cover_time": at,
        "thumbnail_selection": note,
        "thumbnail_options": options,
        "thumbnail_option_id": options[0]["id"],
    }
