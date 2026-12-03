"""Discover and download approved public source videos linked in campaign rules."""

from html import unescape
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
import requests

UA = "Relay/12 (campaign source fetcher)"
VIDEO_EXTS = (".mp4", ".mov", ".m4v")


def _extract_urls(plan):
    parts = [plan.get("description", ""), *(plan.get("rules") or []), *(plan.get("rule_sources") or [])]
    blob = "\n".join(str(p) for p in parts if p)
    found = re.findall(r"https://[^\s)\]\"'<>]+", blob, re.IGNORECASE)
    return list(dict.fromkeys(u.rstrip(".,;:") for u in found))


def _gdrive_folder_entries(folder_id, prefix="", depth=0, budget=None):
    """Read a public Google Drive folder via embeddedfolderview (up to 2 levels deep)."""
    if budget is None:
        budget = {"folders": 0}
    if depth > 2 or budget["folders"] >= 8:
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
            items.append({
                "id": f"gdrive:{item_id}",
                "title": label,
                "filename": title if title.lower().endswith(".mp4") else Path(title).stem + ".mp4",
                "kind": "gdrive_file",
                "file_id": item_id,
                "url": f"https://drive.google.com/file/d/{item_id}/view",
                "downloadable": True,
                "note": "Google Drive public video",
            })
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

        # 5. YouTube video, Shorts, or Live link (not channel handles)
        yt_id = None
        if host == "youtu.be":
            m_yt = re.fullmatch(r"/([A-Za-z0-9_-]{11})/?", path)
            if m_yt:
                yt_id = m_yt.group(1)
        elif host in ("www.youtube.com", "youtube.com", "m.youtube.com"):
            if path == "/watch":
                v = (parse_qs(p.query).get("v") or [None])[0]
                if v and re.fullmatch(r"[A-Za-z0-9_-]{11}", v):
                    yt_id = v
            else:
                m_sh = re.match(r"^/(?:shorts|live)/([A-Za-z0-9_-]{11})(?:/|$)", path)
                if m_sh:
                    yt_id = m_sh.group(1)
        if yt_id:
            add({
                "id": f"youtube:{yt_id}",
                "title": f"YouTube video ({yt_id})",
                "filename": f"youtube-{yt_id}.mp4",
                "kind": "youtube_video",
                "url": f"https://www.youtube.com/watch?v={yt_id}",
                "downloadable": yt_dlp_ok,
                "note": "Downloads via yt-dlp" if yt_dlp_ok else "Install yt-dlp on PATH to download directly, or open link",
            })
            continue

        # 6. TikTok video link
        if host.endswith("tiktok.com"):
            m_tt = re.search(r"/@([A-Za-z0-9_.-]+)/video/(\d+)", path)
            if m_tt or host in ("vm.tiktok.com", "vt.tiktok.com"):
                tt_id = m_tt.group(2) if m_tt else re.sub(r"[^A-Za-z0-9_-]", "", path)[:16] or "clip"
                handle = f"@{m_tt.group(1)}" if m_tt else "TikTok"
                add({
                    "id": f"tiktok:{tt_id}",
                    "title": f"TikTok video ({handle})",
                    "filename": f"tiktok-{tt_id}.mp4",
                    "kind": "tiktok_video",
                    "url": u,
                    "downloadable": yt_dlp_ok,
                    "note": "Downloads via yt-dlp" if yt_dlp_ok else "Install yt-dlp on PATH to download directly, or open link",
                })

    return items


def resolve_source_url(url):
    """Turn a single public HTTPS URL (YouTube, TikTok, Drive, Dropbox, direct MP4) into a downloadable source item."""
    raw = str(url or "").strip()
    if not raw.lower().startswith("https://"):
        raise ValueError("Enter a public HTTPS video URL (YouTube, TikTok, Google Drive, Dropbox, or direct MP4).")
    items = discover_campaign_sources({"description": raw, "rules": [], "rule_sources": []})
    if not items:
        raise ValueError("Unsupported video link. Paste a YouTube, YouTube Shorts, TikTok, Google Drive, Dropbox, or direct MP4 URL.")
    return items[0]


def _stream_download(url, dest_path, max_bytes):
    with requests.get(url, headers={"User-Agent": UA}, stream=True, timeout=(10, 60), allow_redirects=True) as r:
        r.raise_for_status()
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            raise ValueError("This link returned a webpage instead of a video (it may be private or require sign-in).")
        total = 0
        with Path(dest_path).open("wb") as out:
            for chunk in r.iter_content(1024 * 256):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Source video exceeds the {max_bytes // (1024**3)} GB limit.")
                out.write(chunk)
        if total < 4096:
            raise ValueError("Downloaded file is too small to be a valid video.")
        return total


def download_campaign_source(item, dest_path, max_bytes=10 * 1024**3):
    """Download a discovered campaign source video to *dest_path*."""
    dest = Path(dest_path)
    kind = item.get("kind")
    try:
        if kind == "gdrive_file":
            fid = item.get("file_id")
            if not fid or not re.fullmatch(r"[A-Za-z0-9_-]{15,}", fid):
                raise ValueError("Invalid Google Drive file ID.")
            dl_url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
            return _stream_download(dl_url, dest, max_bytes)

        if kind == "dropbox_file":
            p = urlsplit(item["url"])
            qs = parse_qs(p.query)
            qs["dl"] = ["1"]
            dl_url = urlunsplit((p.scheme, p.netloc, p.path, urlencode(qs, doseq=True), ""))
            return _stream_download(dl_url, dest, max_bytes)

        if kind == "direct_mp4":
            p = urlsplit(item["url"])
            if p.scheme != "https" or not p.hostname:
                raise ValueError("Only HTTPS video URLs can be downloaded.")
            return _stream_download(item["url"], dest, max_bytes)

        if kind in ("youtube_video", "tiktok_video"):
            cobalt_url = (os.environ.get("COBALT_API_URL") or "").strip().rstrip("/")
            if cobalt_url:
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
                            return _stream_download(dl, dest, max_bytes)
                except Exception:
                    pass

            yt_dlp = shutil.which("yt-dlp")
            if not yt_dlp:
                raise ValueError("Install yt-dlp on PATH to download YouTube/TikTok videos automatically.")
            yt_cmd = [yt_dlp, "--no-playlist"]
            if shutil.which("node"):
                yt_cmd += ["--js-runtimes", "node"]
            yt_cmd += [
                "-f", "bestvideo[ext=mp4][height<=1080][fps>=50]+bestaudio[ext=m4a]/bestvideo[ext=mp4][height<=1080]+bestaudio[ext=m4a]/best[ext=mp4][height<=1080]/best[ext=mp4]/best",
                "--merge-output-format", "mp4",
                "-o", str(dest),
                item["url"],
            ]
            proc = subprocess.run(
                yt_cmd,
                capture_output=True,
                text=True,
                timeout=600,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if proc.returncode != 0 or not dest.is_file():
                err = proc.stderr.strip()[:220] or "unknown error"
                if "429" in err or "not a bot" in err.lower() or "403" in err:
                    raise ValueError("YouTube blocked the cloud server IP. Tap 'Grab / URL' → '1. Open CnvMP3' on your phone to grab 1080p MP4, then tap '2. Pick MP4'.")
                raise ValueError("yt-dlp download failed: " + err)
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
