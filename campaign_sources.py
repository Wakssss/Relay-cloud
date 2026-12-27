"""Discover, preview, and download approved public source videos (YouTube, TikTok, Drive, Dropbox, direct MP4)."""

from html import unescape
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit
import requests

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
VIDEO_EXTS = (".mp4", ".mov", ".m4v")


def extract_first_url(raw):
    """Extract the first video URL from pasted text (handles iOS YouTube/TikTok share messages, http://, and bare domains)."""
    text = str(raw or "").strip()
    if not text:
        return ""
    m = re.search(r"https?://[^\s)\]\"'<>]+", text, re.IGNORECASE)
    if m:
        url = m.group(0).rstrip(".,;:!?")
        if url.lower().startswith("http://"):
            url = "https://" + url[7:]
        return url
    m_bare = re.search(
        r"(?:(?:www\.|m\.|vm\.|vt\.|music\.|next\.|app\.|clips\.)?(?:youtube\.com|youtu\.be|tiktok\.com|instagram\.com|twitch\.tv|kick\.com|drive\.google\.com|dropbox\.com|frame\.io|f\.io)/[^\s)\]\"'<>]+)",
        text,
        re.IGNORECASE,
    )
    if m_bare:
        return "https://" + m_bare.group(0).rstrip(".,;:!?")
    return text


def parse_timestamp_seconds(raw):
    """Parse 'MM:SS', 'HH:MM:SS', '16m14s', or raw seconds into a non-negative float, or None if blank."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    # Pure number (seconds)
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    # YouTube style: 1h2m3s, 16m14s, 95s
    m_yt = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s?)?", text, re.IGNORECASE)
    if m_yt and any(m_yt.groups()) and re.search(r"[hms]", text, re.IGNORECASE):
        h = float(m_yt.group(1) or 0)
        m = float(m_yt.group(2) or 0)
        s = float(m_yt.group(3) or 0)
        return h * 3600 + m * 60 + s
    # Clock style: MM:SS or HH:MM:SS
    parts = text.split(":")
    if len(parts) in (2, 3) and all(re.fullmatch(r"\d+(?:\.\d+)?", p.strip()) for p in parts):
        nums = [float(p.strip()) for p in parts]
        if len(nums) == 2:
            return nums[0] * 60 + nums[1]
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    raise ValueError(f"Invalid timestamp '{text}'. Use MM:SS (e.g. 16:14), HH:MM:SS, or seconds.")


def format_timestamp(seconds):
    """Format seconds as HH:MM:SS (or HH:MM:SS.d) for yt-dlp --download-sections and ffmpeg."""
    sec = max(0.0, float(seconds))
    whole = int(sec)
    frac = sec - whole
    h = whole // 3600
    m = (whole % 3600) // 60
    s = whole % 60
    if frac >= 0.05:
        return f"{h:02d}:{m:02d}:{s + frac:04.1f}"
    return f"{h:02d}:{m:02d}:{s:02d}"


def safe_filename_from_title(title, fallback="video", suffix=".mp4"):
    cleaned = re.sub(r"[^\w\s-]", "", str(title or ""), flags=re.ASCII)
    cleaned = re.sub(r"[\s-]+", "_", cleaned).strip("_")[:64]
    base = cleaned or fallback
    return base if base.lower().endswith(suffix) else base + suffix


def _extract_urls(plan):
    parts = [plan.get("description", ""), *(plan.get("rules") or []), *(plan.get("rule_sources") or [])]
    blob = "\n".join(str(p) for p in parts if p)
    found = re.findall(r"https://[^\s)\]\"'<>]+", blob, re.IGNORECASE)
    return list(dict.fromkeys(u.rstrip(".,;:") for u in found))


_SCOUT_EXAMPLE_NAME_RE = re.compile(
    r"(?:snapinsta|ssstik|snaptik|savetik|igdownloader|example|sample|reference|inspo|inspiration|"
    r"ref_clip|short_ref|reel_example|viral_example|winning_clip|model_clip|demo_clip)",
    re.I,
)
_SCOUT_EXAMPLE_FOLDER_RE = re.compile(
    r"(?:^|[\s/_\-])(?:examples?|samples?|references?|inspo|inspiration|shorts?|reels?|tiktoks?|"
    r"winning[\s_\-]*clips?|viral[\s_\-]*clips?|demo[\s_\-]*clips?)(?:$|[\s/_\-])",
    re.I,
)


def classify_campaign_video_role(name: str, folder_name: str = "", filesize: int = 0, has_large_master: bool = False) -> str:
    """Classify a campaign-provided video file as 'scout_example' (reference short) or 'master' (full source)."""
    n_txt = str(name or "").strip()
    f_txt = str(folder_name or "").strip()
    if _SCOUT_EXAMPLE_NAME_RE.search(n_txt) or _SCOUT_EXAMPLE_FOLDER_RE.search(f_txt):
        return "scout_example"
    if has_large_master and filesize and 0 < int(filesize) < 35 * 1024 * 1024:
        return "scout_example"
    return "master"


def _gdrive_folder_entries(folder_id, prefix="", depth=0, budget=None):
    """Read a public Google Drive folder via embeddedfolderview (up to 3 levels deep), separating masters from Scout example shorts."""
    if budget is None:
        budget = {"folders": 0}
    if depth > 3 or budget["folders"] >= 14:
        return []
    budget["folders"] += 1
    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=(5, 12))
        if not r.ok:
            return []
    except requests.RequestException:
        return []
    pattern = re.compile(
        r'href="https://drive\.google\.com/(file/d|drive/folders)/([A-Za-z0-9_-]{15,})[^"]*"[^>]*>'
        r'.*?<div class="flip-entry-title">([^<]+)<',
        re.S,
    )
    items = []
    seen = set()
    for kind, item_id, raw_title in pattern.findall(r.text):
        if item_id in seen:
            continue
        seen.add(item_id)
        title = unescape(raw_title).strip()
        label = f"{prefix}/{title}" if prefix else title
        if kind == "drive/folders":
            items.extend(_gdrive_folder_entries(item_id, prefix=label, depth=depth + 1, budget=budget))
        elif title.lower().endswith(VIDEO_EXTS):
            role = classify_campaign_video_role(title, folder_name=prefix)
            is_ex = role == "scout_example"
            items.append({
                "id": f"gdrive:{item_id}",
                "title": f"Scout Example · {label}" if is_ex else label,
                "filename": title if title.lower().endswith(".mp4") else Path(title).stem + ".mp4",
                "kind": "gdrive_file",
                "role": role,
                "is_scout_example": is_ex,
                "folder_name": prefix,
                "file_id": item_id,
                "url": f"https://drive.google.com/file/d/{item_id}/view",
                "downloadable": True,
                "note": "Scout example short (Google Drive)" if is_ex else "Google Drive public video",
            })
    if depth == 0:
        items.sort(key=lambda it: (0 if it.get("role") != "scout_example" else 1, it.get("title") or ""))
    return items


def discover_campaign_sources(plan):
    """Extract downloadable source video links from a campaign's saved rules and Drive folders."""
    if not plan:
        return []
    urls = _extract_urls(plan)
    yt_dlp_ok = bool(shutil.which("yt-dlp"))
    items = []
    seen_ids = set()

    def add(item):
        if item["id"] not in seen_ids:
            seen_ids.add(item["id"])
            items.append(item)

    budget = {"folders": 0}
    for u in urls:
        p = urlsplit(u)
        host = (p.hostname or "").lower()
        path = p.path or ""

        # 1. Google Drive folder
        m_folder = re.search(r"/drive/folders/([A-Za-z0-9_-]{15,})", path) if "drive.google.com" in host else None
        if m_folder:
            folder_id = m_folder.group(1)
            folder_items = _gdrive_folder_entries(folder_id, budget=budget)
            for it in folder_items:
                add(it)
            continue

        # 2. Google Drive single file
        if "drive.google.com" in host:
            m_file = re.search(r"/file/d/([A-Za-z0-9_-]{15,})", path)
            fid = m_file.group(1) if m_file else (parse_qs(p.query).get("id") or [None])[0]
            if fid and re.fullmatch(r"[A-Za-z0-9_-]{15,}", fid):
                add({
                    "id": f"gdrive:{fid}",
                    "title": f"Google Drive video ({fid[:8]})",
                    "filename": f"gdrive-{fid[:8]}.mp4",
                    "kind": "gdrive_file",
                    "file_id": fid,
                    "url": u,
                    "downloadable": True,
                    "note": "Google Drive file link",
                })
            continue

        # 3. Dropbox file
        if "dropbox.com" in host and any(path.lower().endswith(ext) for ext in VIDEO_EXTS):
            name = Path(path).name or "dropbox-source.mp4"
            add({
                "id": f"dropbox:{u}",
                "title": name,
                "filename": name if name.lower().endswith(".mp4") else Path(name).stem + ".mp4",
                "kind": "dropbox_file",
                "url": u,
                "downloadable": True,
                "note": "Dropbox shared video",
            })
            continue

        # 3b. Frame.io share link (f.io/... or next.frame.io/share/...)
        if host in ("f.io", "frame.io", "next.frame.io", "app.frame.io") and path and path != "/":
            expanded = []
            target_aid = None
            try:
                _, target_aid = _frameio_parse_ids(u)
                expanded = _list_frameio_share_assets(u)
                if target_aid and expanded:
                    exact = [e for e in expanded if str(e.get("asset_id") or "").lower() == target_aid.lower()]
                    if exact:
                        expanded = exact
            except Exception:
                expanded = []
            if expanded:
                for ent in expanded:
                    role = ent.get("role") or "master"
                    size_txt = _fmt_bytes(ent.get("filesize"))
                    folder_txt = ent.get("folder_name") or ""
                    meta_bits = [b for b in (folder_txt, size_txt) if b]
                    note_prefix = "Scout example short (Frame.io)" if role == "scout_example" else "Frame.io master video"
                    add({
                        "id": f"frameio:{ent['share_id']}:{ent['asset_id']}",
                        "asset_id": ent["asset_id"],
                        "share_id": ent["share_id"],
                        "title": ent["display_title"],
                        "filename": ent["filename"],
                        "kind": "frameio_share",
                        "role": role,
                        "is_scout_example": role == "scout_example",
                        "folder_name": folder_txt,
                        "filesize": ent.get("filesize"),
                        "url": ent["view_url"],
                        "downloadable": True,
                        "note": f"{note_prefix}{' · ' + ' · '.join(meta_bits) if meta_bits else ''}",
                    })
            else:
                add({
                    "id": f"frameio:{u}",
                    "asset_id": target_aid,
                    "title": "Frame.io campaign master",
                    "filename": "frameio-source.mp4",
                    "kind": "frameio_share",
                    "role": "master",
                    "url": u,
                    "downloadable": True,
                    "note": "Frame.io shared video",
                })
            continue

        # 4. Direct HTTPS MP4 link
        if any(path.lower().endswith(ext) for ext in VIDEO_EXTS):
            name = Path(path).name or "campaign-source.mp4"
            add({
                "id": f"direct:{u}",
                "title": name,
                "filename": name if name.lower().endswith(".mp4") else Path(name).stem + ".mp4",
                "kind": "direct_mp4",
                "url": u,
                "downloadable": True,
                "note": "Direct HTTPS video link",
            })
            continue

        # 5. YouTube video, Shorts, Live, or Embed link (not channel handles)
        yt_id = None
        if host == "youtu.be":
            m_yt = re.match(r"^/([A-Za-z0-9_-]{11})(?:/|$)", path)
            if m_yt:
                yt_id = m_yt.group(1)
        elif host in ("www.youtube.com", "youtube.com", "m.youtube.com", "music.youtube.com"):
            if path == "/watch":
                v = (parse_qs(p.query).get("v") or [None])[0]
                if v and re.fullmatch(r"[A-Za-z0-9_-]{11}", v):
                    yt_id = v
            else:
                m_sh = re.match(r"^/(?:shorts|live|embed|v)/([A-Za-z0-9_-]{11})(?:/|$)", path)
                if m_sh:
                    yt_id = m_sh.group(1)
        if yt_id:
            qs = parse_qs(p.query)
            raw_t = (qs.get("t") or qs.get("start") or [None])[0]
            url_start = None
            if raw_t:
                try:
                    url_start = parse_timestamp_seconds(raw_t)
                except ValueError:
                    url_start = None
            add({
                "id": f"youtube:{yt_id}",
                "video_id": yt_id,
                "title": f"YouTube video ({yt_id})",
                "filename": f"youtube-{yt_id}.mp4",
                "kind": "youtube_video",
                "url": f"https://www.youtube.com/watch?v={yt_id}",
                "url_start_seconds": url_start,
                "downloadable": yt_dlp_ok,
                "note": "Downloads via yt-dlp" if yt_dlp_ok else "Install yt-dlp on PATH to download directly, or open link",
            })
            continue

        # 6. TikTok video link (full URL, /t/ share link, vm/vt short link, m.tiktok.com/v/ link)
        if host.endswith("tiktok.com"):
            m_tt = re.search(r"/@([A-Za-z0-9_.-]+)/(?:video|photo)/(\d+)", path)
            m_short = re.match(r"^/t/([A-Za-z0-9_-]+)", path)
            m_mobile = re.match(r"^/v/(\d+)", path)
            if m_tt or m_short or m_mobile or host in ("vm.tiktok.com", "vt.tiktok.com"):
                if m_tt:
                    tt_id = m_tt.group(2)
                    handle = f"@{m_tt.group(1)}"
                elif m_mobile:
                    tt_id = m_mobile.group(1)
                    handle = "TikTok"
                elif m_short:
                    tt_id = m_short.group(1)[:18]
                    handle = "TikTok"
                else:
                    tt_id = re.sub(r"[^A-Za-z0-9_-]", "", path)[:18] or "clip"
                    handle = "TikTok"
                add({
                    "id": f"tiktok:{tt_id}",
                    "title": f"TikTok video ({handle})",
                    "filename": f"tiktok-{tt_id}.mp4",
                    "kind": "tiktok_video",
                    "url": u,
                    "downloadable": yt_dlp_ok,
                    "note": "Downloads via yt-dlp" if yt_dlp_ok else "Install yt-dlp on PATH to download directly, or open link",
                })
                continue

        # 7. Instagram Reel / post link
        if host.endswith("instagram.com"):
            m_ig = re.match(r"^/(?:reel|reels|p)/([A-Za-z0-9_-]+)", path)
            if m_ig:
                code = m_ig.group(1)
                add({
                    "id": f"instagram:{code}",
                    "title": f"Instagram Reel ({code})",
                    "filename": f"instagram-{code}.mp4",
                    "kind": "instagram_video",
                    "url": f"https://www.instagram.com/reel/{code}/",
                    "downloadable": yt_dlp_ok,
                    "note": "Downloads via yt-dlp" if yt_dlp_ok else "Install yt-dlp on PATH",
                })
                continue

        # 8. Twitch clip or VOD link (clips.twitch.tv/<slug>, twitch.tv/<ch>/clip/<slug>, twitch.tv/videos/<id>)
        if host.endswith("twitch.tv"):
            m_tw_clip_sub = re.match(r"^/([A-Za-z0-9_-]{6,})", path) if host == "clips.twitch.tv" else None
            m_tw_clip = re.match(r"^/([A-Za-z0-9_]+)/clip/([A-Za-z0-9_-]+)", path)
            m_tw_vod = re.match(r"^/videos/(\d+)", path)
            if m_tw_clip_sub:
                slug = m_tw_clip_sub.group(1)
                add({
                    "id": f"twitch:clip:{slug}",
                    "title": f"Twitch Clip ({slug[:20]})",
                    "filename": f"twitch-{slug[:24]}.mp4",
                    "kind": "twitch_video",
                    "twitch_type": "clip",
                    "clip_slug": slug,
                    "url": f"https://clips.twitch.tv/{slug}",
                    "downloadable": yt_dlp_ok,
                    "note": "Downloads via yt-dlp" if yt_dlp_ok else "Install yt-dlp on PATH",
                })
                continue
            if m_tw_clip:
                ch, slug = m_tw_clip.group(1), m_tw_clip.group(2)
                add({
                    "id": f"twitch:clip:{slug}",
                    "title": f"Twitch Clip ({ch})",
                    "filename": f"twitch-{ch}-{slug[:16]}.mp4",
                    "kind": "twitch_video",
                    "twitch_type": "clip",
                    "channel": ch,
                    "clip_slug": slug,
                    "url": f"https://www.twitch.tv/{ch}/clip/{slug}",
                    "downloadable": yt_dlp_ok,
                    "note": "Downloads via yt-dlp" if yt_dlp_ok else "Install yt-dlp on PATH",
                })
                continue
            if m_tw_vod:
                vod_id = m_tw_vod.group(1)
                t_raw = (parse_qs(p.query).get("t") or [""])[0]
                start_hint = parse_timestamp_seconds(t_raw) if t_raw else None
                add({
                    "id": f"twitch:vod:{vod_id}",
                    "title": f"Twitch VOD ({vod_id})",
                    "filename": f"twitch-vod-{vod_id}.mp4",
                    "kind": "twitch_video",
                    "twitch_type": "vod",
                    "video_id": vod_id,
                    "url": f"https://www.twitch.tv/videos/{vod_id}",
                    "url_start_seconds": start_hint,
                    "downloadable": yt_dlp_ok,
                    "note": "Downloads via yt-dlp (use Start–End trim for long VODs)" if yt_dlp_ok else "Install yt-dlp on PATH",
                })
                continue

        # 9. Kick clip or VOD link (kick.com/<ch>/clips/<id>, kick.com/<ch>?clip=<id>, kick.com/video/<uuid>, kick.com/<ch>/videos/<uuid>)
        if host.endswith("kick.com"):
            q_kick = parse_qs(p.query)
            m_k_clip = re.match(r"^/([A-Za-z0-9_.-]+)/clips/([A-Za-z0-9_-]+)", path)
            m_k_vod1 = re.match(r"^/video/([A-Za-z0-9_-]+)", path)
            m_k_vod2 = re.match(r"^/([A-Za-z0-9_.-]+)/videos/([A-Za-z0-9_-]+)", path)
            clip_q = (q_kick.get("clip") or [""])[0].strip()
            if m_k_clip:
                ch, cid = m_k_clip.group(1), m_k_clip.group(2)
                add({
                    "id": f"kick:clip:{cid}",
                    "title": f"Kick Clip ({ch})",
                    "filename": f"kick-{ch}-{cid[:16]}.mp4",
                    "kind": "kick_video",
                    "kick_type": "clip",
                    "channel": ch,
                    "clip_id": cid,
                    "url": f"https://kick.com/{ch}/clips/{cid}",
                    "downloadable": True,
                    "note": "Downloads via Kick / yt-dlp",
                })
                continue
            if clip_q:
                ch = path.strip("/").split("/")[0] or "kick"
                add({
                    "id": f"kick:clip:{clip_q}",
                    "title": f"Kick Clip ({ch})",
                    "filename": f"kick-{ch}-{clip_q[:16]}.mp4",
                    "kind": "kick_video",
                    "kick_type": "clip",
                    "channel": ch,
                    "clip_id": clip_q,
                    "url": f"https://kick.com/{ch}/clips/{clip_q}",
                    "downloadable": True,
                    "note": "Downloads via Kick / yt-dlp",
                })
                continue
            if m_k_vod1 or m_k_vod2:
                if m_k_vod2:
                    ch, vid = m_k_vod2.group(1), m_k_vod2.group(2)
                    canon = f"https://kick.com/{ch}/videos/{vid}"
                else:
                    ch, vid = "", m_k_vod1.group(1)
                    canon = f"https://kick.com/video/{vid}"
                t_raw = (q_kick.get("t") or [""])[0]
                start_hint = parse_timestamp_seconds(t_raw) if t_raw else None
                add({
                    "id": f"kick:vod:{vid}",
                    "title": f"Kick VOD ({ch or vid[:12]})",
                    "filename": f"kick-vod-{vid[:16]}.mp4",
                    "kind": "kick_video",
                    "kick_type": "vod",
                    "channel": ch,
                    "video_id": vid,
                    "url": canon,
                    "url_start_seconds": start_hint,
                    "downloadable": yt_dlp_ok,
                    "note": "Downloads via yt-dlp (use Start–End trim for long VODs)" if yt_dlp_ok else "Install yt-dlp on PATH",
                })
                continue

    return items


def resolve_source_url(url):
    """Turn a single public HTTPS URL (or share text containing one) into a downloadable source item."""
    raw = extract_first_url(url)
    if not raw.lower().startswith("https://"):
        raise ValueError("Enter a public HTTPS video URL (YouTube, Twitch, Kick, TikTok, Instagram, Google Drive, Dropbox, or direct MP4).")
    items = discover_campaign_sources({"description": raw, "rules": [], "rule_sources": []})
    if not items:
        raise ValueError("Unsupported video link. Paste a YouTube, Twitch, Kick, TikTok, Instagram, Google Drive, Dropbox, or direct MP4 URL.")
    return items[0]


def preview_source_url(url):
    """Fast metadata preview (title, author, thumbnail, canonical URL) using official oEmbed / public metadata."""
    item = resolve_source_url(url)
    kind = item.get("kind")
    canonical = item.get("url", "")
    title = item.get("title") or ""
    author = str(item.get("channel") or "").strip()
    thumbnail_url = ""
    platform = (
        "youtube" if kind == "youtube_video"
        else "tiktok" if kind == "tiktok_video"
        else "instagram" if kind == "instagram_video"
        else "twitch" if kind == "twitch_video"
        else "kick" if kind == "kick_video"
        else "gdrive" if kind == "gdrive_file"
        else "dropbox" if kind == "dropbox_file"
        else "frameio" if kind == "frameio_share"
        else "direct"
    )

    if kind == "youtube_video":
        vid = item.get("video_id") or ""
        if vid:
            thumbnail_url = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        try:
            r = requests.get(
                f"https://www.youtube.com/oembed?url={quote(canonical, safe='')}&format=json",
                headers={"User-Agent": UA},
                timeout=(5, 8),
            )
            if r.ok:
                data = r.json()
                title = str(data.get("title") or title).strip()
                author = str(data.get("author_name") or "").strip()
                thumbnail_url = str(data.get("thumbnail_url") or thumbnail_url).strip()
        except Exception:
            pass
    elif kind == "tiktok_video":
        # Resolve vm.tiktok.com / vt.tiktok.com / tiktok.com/t/... short links to canonical URL for oEmbed
        resolved_url = canonical
        if any(seg in canonical for seg in ("/t/", "vm.tiktok.com", "vt.tiktok.com")):
            try:
                rr = requests.get(
                    canonical,
                    headers={"User-Agent": UA},
                    allow_redirects=True,
                    stream=True,
                    timeout=(5, 10),
                )
                if rr.url and "tiktok.com" in rr.url:
                    resolved_url = rr.url.split("?")[0]
                rr.close()
            except Exception:
                pass
        try:
            r = requests.get(
                f"https://www.tiktok.com/oembed?url={quote(resolved_url, safe='')}",
                headers={"User-Agent": UA},
                timeout=(5, 8),
            )
            if r.ok:
                data = r.json()
                title = str(data.get("title") or title).strip()
                author = str(data.get("author_unique_id") or data.get("author_name") or "").strip()
                if author and not author.startswith("@"):
                    author = "@" + author
                thumbnail_url = str(data.get("thumbnail_url") or "").strip()
                canonical = resolved_url
        except Exception:
            canonical = resolved_url
        if not author:
            m_handle = re.search(r"/@([A-Za-z0-9_.-]+)/(?:video|photo)/", canonical)
            if m_handle:
                author = "@" + m_handle.group(1)
    elif kind == "twitch_video":
        try:
            r = requests.get(canonical, headers={"User-Agent": UA}, timeout=(5, 8))
            if r.ok and r.text:
                m_t = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', r.text, re.I)
                m_i = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', r.text, re.I)
                if m_t:
                    cand_t = unescape(m_t.group(1)).replace(" - Twitch", "").strip()
                    if cand_t and cand_t.lower() not in ("twitch", "twitch.tv", "twitch tv"):
                        title = cand_t
                if m_i:
                    thumbnail_url = unescape(m_i.group(1)).strip()
        except Exception:
            pass
    elif kind == "kick_video":
        try:
            cid = item.get("clip_id")
            vid = item.get("video_id")
            api_url = (
                f"https://kick.com/api/v2/clips/{quote(str(cid), safe='')}"
                if cid
                else (f"https://kick.com/api/v1/video/{quote(str(vid), safe='')}" if vid else "")
            )
            if api_url:
                r = requests.get(
                    api_url,
                    headers={"User-Agent": UA, "Accept": "application/json"},
                    timeout=(5, 8),
                )
                if r.ok:
                    raw_d = r.json()
                    clip_d = raw_d.get("clip") if isinstance(raw_d, dict) and isinstance(raw_d.get("clip"), dict) else raw_d
                    if isinstance(clip_d, dict):
                        title = str(clip_d.get("title") or (clip_d.get("livestream") or {}).get("session_title") or title).strip()
                        ch_obj = clip_d.get("channel") or (clip_d.get("livestream") or {}).get("channel") or {}
                        if isinstance(ch_obj, dict) and (ch_obj.get("slug") or ch_obj.get("username")):
                            author = str(ch_obj.get("slug") or ch_obj.get("username"))
                        thumbnail_url = str(clip_d.get("thumbnail_url") or (clip_d.get("livestream") or {}).get("thumbnail") or "").strip()
        except Exception:
            pass

    suggested_filename = safe_filename_from_title(
        title,
        fallback=Path(item.get("filename") or "source.mp4").stem,
    )
    return {
        "ok": True,
        "kind": kind,
        "platform": platform,
        "url": canonical,
        "title": title,
        "author": author,
        "thumbnail_url": thumbnail_url,
        "suggested_filename": suggested_filename,
        "url_start_seconds": item.get("url_start_seconds"),
        "downloadable": bool(item.get("downloadable")),
    }


def _is_low_ram_cloud():
    return (
        os.name != "nt"
        and bool(os.environ.get("RENDER"))
        and str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() not in ("1", "true", "yes")
    )


def _probe_remote_content_length(url):
    """Return remote file size in bytes using a 1-byte Range GET (works on S3/Frame.io presigned URLs that reject HEAD)."""
    try:
        with requests.get(
            url,
            headers={"User-Agent": UA, "Range": "bytes=0-0"},
            stream=True,
            timeout=(8, 15),
            allow_redirects=True,
        ) as r:
            if r.status_code == 206:
                cr = str(r.headers.get("Content-Range") or "")
                m = re.search(r"/(\d+)$", cr)
                if m:
                    return int(m.group(1))
            if r.ok:
                cl = int(r.headers.get("Content-Length") or 0)
                if cl > 1:
                    return cl
    except Exception:
        pass
    return 0


def _stream_trim_remote_url(url, dest_path, start_sec=None, end_sec=None, progress_cb=None):
    """Stream-copy only [start_sec, end_sec] directly over HTTPS Range requests without downloading the whole multi-GB file."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    dest = Path(dest_path)
    tmp = dest.with_suffix(".rtrim.mp4")
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-user_agent", UA,
        "-threads", "1",
    ]
    if start_sec is not None and float(start_sec) > 0:
        cmd += ["-ss", f"{float(start_sec):.3f}"]
    cmd += ["-i", str(url)]
    if end_sec is not None:
        dur = max(1.0, float(end_sec) - float(start_sec or 0.0))
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-c", "copy", "-movflags", "+faststart", str(tmp)]
    if progress_cb:
        label_s = format_timestamp(start_sec or 0)
        label_e = format_timestamp(end_sec) if end_sec is not None else "end"
        progress_cb(24, f"Streaming HD section ({label_s}–{label_e})...")
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=300,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if proc.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 16384:
        os.replace(tmp, dest)
        if progress_cb:
            progress_cb(44, "HD section downloaded...")
        return True
    tmp.unlink(missing_ok=True)
    return False


def _stream_download(url, dest_path, max_bytes, progress_cb=None):
    with requests.get(url, headers={"User-Agent": UA}, stream=True, timeout=(10, 60), allow_redirects=True) as r:
        r.raise_for_status()
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            raise ValueError("This link returned a webpage instead of a video (it may be private or require sign-in).")
        content_len = int(r.headers.get("Content-Length") or 0)
        total = 0
        last_pct = -1
        last_advise = 0
        has_fadvise = hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_DONTNEED")
        with Path(dest_path).open("wb") as out:
            for chunk in r.iter_content(1024 * 256):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Source video exceeds the {max_bytes // (1024**3)} GB limit.")
                out.write(chunk)
                # Drop written pages from Linux kernel page cache so large files don't OOM 512MB Render containers
                if has_fadvise and (total - last_advise) >= 16 * 1024 * 1024:
                    try:
                        out.flush()
                        os.posix_fadvise(out.fileno(), 0, total, os.POSIX_FADV_DONTNEED)
                    except OSError:
                        pass
                    last_advise = total
                if progress_cb and content_len > 0:
                    pct = min(44, 10 + int(34 * total / content_len))
                    if pct != last_pct:
                        last_pct = pct
                        progress_cb(pct, f"Downloading video ({int(100 * total / content_len)}%)...")
        if total < 4096:
            raise ValueError("Downloaded file is too small to be a valid video.")
        return total


def _trim_downloaded_file(path, start_sec, end_sec):
    """Trim a downloaded video file in-place using ffmpeg when start/end timestamps were requested."""
    if start_sec is None and end_sec is None:
        return
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return
    src = Path(path)
    tmp = src.with_suffix(".trim.mp4")
    cmd = [ffmpeg, "-y", "-nostdin"]
    if start_sec is not None and start_sec > 0:
        cmd += ["-ss", format_timestamp(start_sec)]
    cmd += ["-i", str(src)]
    if end_sec is not None:
        dur = max(1.0, float(end_sec) - float(start_sec or 0.0))
        cmd += ["-t", f"{dur:.3f}"]
    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(tmp),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=300,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if proc.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 4096:
        os.replace(tmp, src)
    else:
        tmp.unlink(missing_ok=True)


def _fmt_bytes(size):
    try:
        val = float(size)
    except (TypeError, ValueError):
        return ""
    if val <= 0:
        return ""
    if val >= 1024**3:
        return f"{val / (1024**3):.1f} GB"
    if val >= 1024**2:
        return f"{val / (1024**2):.1f} MB"
    return f"{int(round(val / 1024))} KB"


def _frameio_pick_download_url(media: dict) -> str:
    """Pick the best >=720p H.264 MP4 URL (or original) from a Frame.io VideoAsset media object."""
    import base64

    prefer_720 = bool(os.environ.get("RENDER")) and str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() not in ("1", "true", "yes")
    # Strictly >=720p only — never drop down to 540p/360p slop.
    order = ("h264_720", "h264_1080_best", "h264_2160") if prefer_720 else ("h264_1080_best", "h264_2160", "h264_720")
    by_preset = {}
    for tc in (media.get("videoTranscodes") or []):
        u = str((tc or {}).get("downloadUrl") or "")
        if not u:
            continue
        m_tok = re.search(r"[?&]token=([^&]+)", u)
        if m_tok:
            try:
                parts = m_tok.group(1).split(".")
                if len(parts) >= 2:
                    pad = parts[1] + "=" * (-len(parts[1]) % 4)
                    tok_json = base64.urlsafe_b64decode(pad.encode("ascii")).decode("utf-8", errors="ignore")
                    for preset in ("h264_2160", "h264_1080_best", "h264_720"):
                        if preset in tok_json and preset not in by_preset:
                            by_preset[preset] = u
            except Exception:
                pass
        elif ".mp4" in u and "1080" in u and "h264_1080_best" not in by_preset:
            by_preset["h264_1080_best"] = u
        elif ".mp4" in u and "720" in u and "h264_720" not in by_preset:
            by_preset["h264_720"] = u
    for preset in order:
        if by_preset.get(preset):
            return by_preset[preset]
    return str(((media.get("original") or {}).get("downloadUrl")) or "")


def _frameio_parse_ids(url):
    target = str(url or "").strip()
    m_share = re.search(r"/share/([0-9a-f-]{32,36})", target, re.I)
    m_asset = re.search(r"/view/([0-9a-f-]{32,36})", target, re.I)
    if not m_asset:
        qs_aid = (parse_qs(urlsplit(target).query).get("asset_id") or [None])[0]
        if qs_aid and re.fullmatch(r"[0-9a-f-]{32,36}", qs_aid, re.I):
            m_asset_id = qs_aid
        else:
            m_asset_id = None
    else:
        m_asset_id = m_asset.group(1)
    if not m_share:
        resp = requests.get(target, headers={"User-Agent": UA}, allow_redirects=True, timeout=(10, 15))
        final_u = resp.url or ""
        m_share = re.search(r"/share/([0-9a-f-]{32,36})", final_u, re.I)
        if not m_asset_id:
            ma2 = re.search(r"/view/([0-9a-f-]{32,36})", final_u, re.I)
            if ma2:
                m_asset_id = ma2.group(1)
    if not m_share:
        raise ValueError("Could not resolve Frame.io share ID from this link.")
    return m_share.group(1), m_asset_id


def _list_frameio_share_assets(url, max_depth=4, max_assets=60):
    """Recursively list all downloadable VideoAssets inside a Frame.io share (including nested FolderAssets)."""
    import base64

    share_id, _ = _frameio_parse_ids(url)
    b64 = base64.b64encode(share_id.encode("utf-8")).decode("ascii")
    headers = {
        "Content-Type": "application/json",
        "Origin": "https://next.frame.io",
        "User-Agent": UA,
        "apollographql-client-name": "next-web-app",
        "x-frameio-share-authentication": b64,
        "x-frameio-secure-media": "true",
    }

    def _query_folder(folder_id=None):
        arg = f'folderId: "{folder_id}", ' if folder_id else ""
        query = (
            f'{{ share(shareId: "{share_id}") {{ id name assets({arg}page: {{first: 50}}) {{ nodes {{ '
            "id name __typename "
            "... on VideoAsset { filesize media { original { downloadUrl } videoTranscodes { downloadUrl } } } "
            "} } } }"
        )
        gql = requests.post("https://api.frame.io/graphql", json={"query": query}, headers=headers, timeout=(10, 20))
        if not gql.ok:
            raise ValueError(f"Frame.io share lookup failed (HTTP {gql.status_code}).")
        payload = gql.json()
        if payload.get("errors"):
            raise ValueError(f"Frame.io share error: {payload['errors'][0].get('message', 'permission denied')}")
        share_obj = (payload.get("data") or {}).get("share") or {}
        return share_obj.get("name") or "", ((share_obj.get("assets") or {}).get("nodes") or [])

    collected = []
    visited_folders = set()

    def _walk(folder_id=None, folder_name="", depth=0):
        if depth > max_depth or len(collected) >= max_assets:
            return
        share_name, nodes = _query_folder(folder_id)
        for n in nodes:
            if len(collected) >= max_assets:
                break
            tname = n.get("__typename")
            nid = str(n.get("id") or "").strip()
            name = str(n.get("name") or "").strip()
            if tname in ("FolderAsset", "VersionStack") and nid and nid not in visited_folders:
                visited_folders.add(nid)
                try:
                    _walk(nid, name or folder_name, depth + 1)
                except Exception:
                    pass
            elif tname == "VideoAsset" and nid:
                dl_url = _frameio_pick_download_url(n.get("media") or {})
                if not dl_url:
                    continue
                fname = name or "frameio-source.mp4"
                if not any(fname.lower().endswith(ext) for ext in VIDEO_EXTS):
                    fname += ".mp4"
                fsize = n.get("filesize")
                fsize_int = int(fsize) if isinstance(fsize, (int, float)) and fsize > 0 else 0
                collected.append({
                    "share_id": share_id,
                    "share_name": share_name,
                    "asset_id": nid,
                    "name": name or Path(fname).stem,
                    "filename": fname,
                    "folder_name": folder_name,
                    "filesize": fsize_int,
                    "download_url": dl_url,
                    "view_url": f"https://next.frame.io/share/{share_id}/view/{nid}",
                })

    _walk(None, "", 0)
    if not collected:
        return []

    has_large_master = any(c["filesize"] >= 100 * 1024 * 1024 for c in collected)
    example_counter = 0
    for c in collected:
        role = classify_campaign_video_role(
            c["name"],
            folder_name=c["folder_name"],
            filesize=c["filesize"],
            has_large_master=has_large_master,
        )
        c["role"] = role
        if role == "scout_example":
            example_counter += 1
            ctx = c["folder_name"] or c["share_name"] or "Campaign"
            c["display_title"] = f"Scout Example Short #{example_counter} ({ctx[:36]})"
        else:
            c["display_title"] = Path(c["name"]).stem if c["name"].lower().endswith(VIDEO_EXTS) else c["name"]

    # Masters first (largest first so multi-hour full episodes sit at the top), then Scout example shorts
    collected.sort(key=lambda c: (0 if c["role"] == "master" else 1, -(c["filesize"] or 0), c["display_title"]))
    return collected


def _resolve_frameio_share(url, asset_id=None):
    """Resolve an f.io or next.frame.io/share/<uuid>[/view/<asset_id>] link into (filename, direct_mp4_url)."""
    _, url_asset_id = _frameio_parse_ids(url)
    target_aid = str(asset_id or url_asset_id or "").strip().lower()
    assets = _list_frameio_share_assets(url)
    if not assets:
        raise ValueError("No downloadable video asset found in this Frame.io share.")
    if target_aid:
        for a in assets:
            if a["asset_id"].lower() == target_aid:
                return a["filename"], a["download_url"]
    # Default: pick the top master episode (already sorted: masters first, largest first)
    chosen = assets[0]
    return chosen["filename"], chosen["download_url"]


def download_campaign_source(item, dest_path, max_bytes=10 * 1024**3, start_sec=None, end_sec=None, progress_cb=None):
    """Download a discovered source video to *dest_path*, optionally cutting a [start_sec, end_sec] section."""
    dest = Path(dest_path)
    kind = item.get("kind")
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        raise ValueError("End time must be after Start time.")
    try:
        if kind == "frameio_share":
            if progress_cb:
                progress_cb(12, "Resolving Frame.io campaign master...")
            real_name, dl_url = _resolve_frameio_share(item["url"], asset_id=item.get("asset_id"))
            if real_name and "frameio-source" not in real_name.lower():
                item["resolved_filename"] = real_name
                item["title"] = Path(real_name).stem
            if start_sec is not None or end_sec is not None:
                if _stream_trim_remote_url(dl_url, dest, start_sec=start_sec, end_sec=end_sec, progress_cb=progress_cb):
                    return dest.stat().st_size
            elif _is_low_ram_cloud():
                remote_sz = _probe_remote_content_length(dl_url)
                if remote_sz > 550 * 1024 * 1024:
                    if progress_cb:
                        progress_cb(18, f"Large episode ({_fmt_bytes(remote_sz)}) — streaming first 20 min in HD...")
                    if _stream_trim_remote_url(dl_url, dest, start_sec=0.0, end_sec=1200.0, progress_cb=progress_cb):
                        item["chunk_note"] = (
                            f"Imported first 20 min of {_fmt_bytes(remote_sz)} episode to stay within cloud RAM. "
                            "Use Start/End time in Cloud Link for other chapters (e.g. 20:00–40:00)."
                        )
                        return dest.stat().st_size
            _stream_download(dl_url, dest, max_bytes, progress_cb=progress_cb)
            if start_sec is not None or end_sec is not None:
                if progress_cb:
                    progress_cb(42, "Trimming requested timestamp range...")
                _trim_downloaded_file(dest, start_sec, end_sec)
            return dest.stat().st_size

        if kind == "gdrive_file":
            fid = item.get("file_id")
            if not fid or not re.fullmatch(r"[A-Za-z0-9_-]{15,}", fid):
                raise ValueError("Invalid Google Drive file ID.")
            dl_url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
            _stream_download(dl_url, dest, max_bytes, progress_cb=progress_cb)
            if start_sec is not None or end_sec is not None:
                if progress_cb:
                    progress_cb(42, "Trimming requested timestamp range...")
                _trim_downloaded_file(dest, start_sec, end_sec)
            return dest.stat().st_size

        if kind == "dropbox_file":
            p = urlsplit(item["url"])
            qs = parse_qs(p.query)
            qs["dl"] = ["1"]
            dl_url = urlunsplit((p.scheme, p.netloc, p.path, urlencode(qs, doseq=True), ""))
            _stream_download(dl_url, dest, max_bytes, progress_cb=progress_cb)
            if start_sec is not None or end_sec is not None:
                if progress_cb:
                    progress_cb(42, "Trimming requested timestamp range...")
                _trim_downloaded_file(dest, start_sec, end_sec)
            return dest.stat().st_size

        if kind == "direct_mp4":
            p = urlsplit(item["url"])
            if p.scheme != "https" or not p.hostname:
                raise ValueError("Only HTTPS video URLs can be downloaded.")
            if start_sec is not None or end_sec is not None:
                if _stream_trim_remote_url(item["url"], dest, start_sec=start_sec, end_sec=end_sec, progress_cb=progress_cb):
                    return dest.stat().st_size
            _stream_download(item["url"], dest, max_bytes, progress_cb=progress_cb)
            if start_sec is not None or end_sec is not None:
                if progress_cb:
                    progress_cb(42, "Trimming requested timestamp range...")
                _trim_downloaded_file(dest, start_sec, end_sec)
            return dest.stat().st_size

        if kind in ("youtube_video", "tiktok_video", "instagram_video", "twitch_video", "kick_video"):
            # Fast-path for Kick clips via Kick's public API direct clip_url (bypasses yt-dlp overhead when direct MP4/M3U8 is returned)
            if kind == "kick_video" and item.get("clip_id"):
                try:
                    kr = requests.get(
                        f"https://kick.com/api/v2/clips/{quote(str(item['clip_id']), safe='')}",
                        headers={"User-Agent": UA, "Accept": "application/json"},
                        timeout=(6, 12),
                    )
                    if kr.ok:
                        kd = kr.json()
                        clip_obj = kd.get("clip") if isinstance(kd, dict) and isinstance(kd.get("clip"), dict) else kd
                        direct_clip_url = str((clip_obj or {}).get("clip_url") or (clip_obj or {}).get("video_url") or "").strip()
                        if direct_clip_url.startswith("https://"):
                            if direct_clip_url.lower().split("?")[0].endswith(".mp4"):
                                sz = _stream_download(direct_clip_url, dest, max_bytes, progress_cb=progress_cb)
                                if start_sec is not None or end_sec is not None:
                                    _trim_downloaded_file(dest, start_sec, end_sec)
                                    sz = dest.stat().st_size
                                return sz
                            if ".m3u8" in direct_clip_url.lower() and shutil.which("ffmpeg"):
                                ff_cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
                                if start_sec is not None and start_sec > 0:
                                    ff_cmd += ["-ss", str(start_sec)]
                                ff_cmd += ["-i", direct_clip_url]
                                if end_sec is not None and end_sec > (start_sec or 0):
                                    ff_cmd += ["-t", str(max(1.0, end_sec - (start_sec or 0)))]
                                ff_cmd += ["-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", str(dest)]
                                rr = subprocess.run(ff_cmd, capture_output=True, text=True, timeout=180)
                                if rr.returncode == 0 and dest.is_file() and dest.stat().st_size > 1024:
                                    return dest.stat().st_size
                except Exception:
                    pass

            cobalt_url = (os.environ.get("COBALT_API_URL") or "").strip().rstrip("/")
            if cobalt_url and start_sec is None and end_sec is None:
                try:
                    c_headers = {
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                        "User-Agent": UA,
                    }
                    cobalt_key = (os.environ.get("COBALT_API_KEY") or "").strip()
                    if cobalt_key:
                        c_headers["Authorization"] = f"Api-Key {cobalt_key}"
                    resp = requests.post(
                        cobalt_url,
                        json={
                            "url": item["url"],
                            "videoQuality": "1080",
                            "youtubeVideoCodec": "h264",
                            "filenameStyle": "basic",
                        },
                        headers=c_headers,
                        timeout=(10, 30),
                    )
                    if resp.ok:
                        payload = resp.json()
                        dl = payload.get("url") if payload.get("status") in ("tunnel", "redirect") else None
                        if dl and str(dl).startswith("https://"):
                            return _stream_download(dl, dest, max_bytes, progress_cb=progress_cb)
                except Exception:
                    pass

            yt_dlp = shutil.which("yt-dlp")
            if not yt_dlp:
                raise ValueError("Install yt-dlp on PATH to download YouTube/Twitch/Kick/TikTok videos automatically.")
            yt_cmd = [yt_dlp, "--no-playlist", "--newline", "--progress"]
            if shutil.which("node"):
                yt_cmd += ["--js-runtimes", "node"]

            if kind in ("tiktok_video", "instagram_video"):
                fmt = "best[ext=mp4][height>=720]/bestvideo[ext=mp4][height>=720]+bestaudio[ext=m4a]/best[ext=mp4]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best"
            elif kind in ("twitch_video", "kick_video"):
                fmt = "bestvideo[height>=720][height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height>=720][height<=1080][ext=mp4]/best[height>=720]/best"
            else:
                # Strictly prefer 1080p-4K high-fps masters (minimum 720p HD) so vertical crops stay sharp!
                fmt = (
                    "bestvideo[ext=mp4][height>=1080][height<=2160][fps>=50]+bestaudio[ext=m4a]/"
                    "bestvideo[ext=mp4][height>=1080][height<=2160]+bestaudio[ext=m4a]/"
                    "bestvideo[height>=1080][height<=2160]+bestaudio/"
                    "bestvideo[ext=mp4][height>=720]+bestaudio[ext=m4a]/"
                    "best[ext=mp4][height>=720]/best[height>=720]"
                )

            yt_cmd += ["-f", fmt, "--merge-output-format", "mp4"]

            if start_sec is not None or end_sec is not None:
                s_lbl = format_timestamp(start_sec or 0.0)
                e_lbl = format_timestamp(end_sec) if end_sec is not None else "inf"
                yt_cmd += ["--download-sections", f"*{s_lbl}-{e_lbl}", "--force-keyframes-at-cuts"]

            yt_cmd += ["-o", str(dest), item["url"]]

            proc = subprocess.Popen(
                yt_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            last_pct = 10
            tail_lines = []
            try:
                if proc.stdout:
                    for line in proc.stdout:
                        stripped = line.strip()
                        if stripped:
                            tail_lines.append(stripped)
                            if len(tail_lines) > 40:
                                tail_lines.pop(0)
                        m_pct = re.search(r"\[download\]\s+(\d+(?:\.\d+)?)%", line)
                        if m_pct and progress_cb:
                            raw_p = float(m_pct.group(1))
                            mapped = min(43, 10 + int(raw_p * 0.33))
                            if mapped != last_pct:
                                last_pct = mapped
                                progress_cb(mapped, f"Downloading HD video ({int(raw_p)}%)...")
                        elif "[Merger]" in line and progress_cb:
                            progress_cb(44, "Merging HD video & audio...")
                proc.wait(timeout=600)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise ValueError("Download timed out. Try specifying a shorter Start–End timestamp range.")

            if proc.returncode != 0 or not dest.is_file():
                err_lines = [ln for ln in tail_lines if "ERROR:" in ln or "WARNING:" not in ln]
                err = (" | ".join(err_lines[-3:]) or " | ".join(tail_lines[-3:]) or "unknown error")[:260]
                if "requested format is not available" in err.lower():
                    raise ValueError(
                        "This link only offers low-res (<720p) video. CutVelo requires 720p+ HD (1080p+ recommended) so edits never look blurry."
                    )
                if kind == "youtube_video" and ("429" in err or "not a bot" in err.lower() or "403" in err or "sign in" in err.lower()):
                    raise ValueError(
                        "YouTube rate-limited the cloud IP. Open 'Grab / URL' → tap 'Phone Grab' (CnvMP3 or a-Shell mini) to grab 1080p MP4 from your device IP, then pick the MP4."
                    )
                if kind == "tiktok_video" and ("403" in err or "login" in err.lower() or "unavailable" in err.lower()):
                    raise ValueError(
                        "TikTok blocked this link from the cloud server. Open 'Grab / URL' → tap 'Phone Grab (Cobalt)' to save the MP4 on your iPhone, then tap '2. Pick MP4'."
                    )
                if kind == "kick_video" and ("403" in err or "cloudflare" in err.lower() or "impersonat" in err.lower()):
                    raise ValueError(
                        "Kick Cloudflare protection blocked the cloud IP for this link. Open 'Grab / URL' → tap 'Phone Grab (Cobalt)' to save the MP4 on your iPhone, then pick it."
                    )
                if kind == "twitch_video" and ("subscriber" in err.lower() or "sub-only" in err.lower() or "403" in err):
                    raise ValueError(
                        "This Twitch VOD is subscriber-only or restricted. Try a public Twitch Clip or public VOD link."
                    )
                raise ValueError("Video grab failed: " + err)

            # Strictly verify downloaded source resolution is >= 720p HD (block 360p/420p/480p slop)
            ffprobe = shutil.which("ffprobe")
            if ffprobe:
                try:
                    pr = subprocess.run(
                        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(dest)],
                        capture_output=True, text=True, timeout=15,
                    )
                    dims = [int(x) for x in re.findall(r"\d+", pr.stdout or "")]
                    if len(dims) >= 2:
                        w_dl, h_dl = dims[0], dims[1]
                        if min(w_dl, h_dl) < 720:
                            raise ValueError(
                                f"Downloaded video is only {w_dl}×{h_dl} (<720p). CutVelo requires 720p+ HD (1080p+ recommended) so edits stay razor-sharp."
                            )
                except ValueError:
                    raise
                except Exception:
                    pass

            size = dest.stat().st_size
            if size > max_bytes:
                raise ValueError(f"Downloaded video exceeds the {max_bytes // (1024**3)} GB limit.")
            return size

        raise ValueError("Unsupported campaign source type.")
    except Exception:
        dest.unlink(missing_ok=True)
        for leftover in dest.parent.glob(dest.stem + ".*"):
            leftover.unlink(missing_ok=True)
        raise
