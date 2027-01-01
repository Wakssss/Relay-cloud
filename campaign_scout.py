"""Campaign Source Files Crawler, Financials Parser, and Multi-Platform Content Scout (YouTube, Shorts, TikTok, Reddit)."""

from concurrent.futures import ThreadPoolExecutor
import html
import json
import re
import urllib.parse
import requests

URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.I)

STREAMER_BLOCK_RE = re.compile(
    r"\b(twitch|kick\.com|livestream|live\s*stream|full\s*vod|just\s*chatting|irl\s*stream|streamer|kai\s*cenat|ishowspeed|adin\s*ross|xqc|jynxzi)\b",
    re.I,
)

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BROWSER_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept-Language": "en-US,en;q=0.9",
}

_STOP_WORDS = frozenset({
    "the", "and", "for", "with", "from", "this", "that", "your", "you", "are",
    "was", "were", "have", "has", "how", "what", "why", "when", "where", "who",
    "best", "top", "new", "viral", "video", "videos", "short", "shorts", "clip",
    "clips", "tiktok", "youtube", "reels", "edit", "edits", "highlights", "moments",
})


def parse_campaign_financials(item):
    """Extract separated money_left, pay_rate, and is_new_release fields from a campaign listing."""
    summary = str(item.get("listing_summary") or "").replace("\u2066", "").replace("\u2069", "").strip()
    rate = str(item.get("rate") or "").strip()
    budget = str(item.get("budget_display") or "").strip()
    age = str(item.get("listed_age") or "").strip().lower()

    money_left = str(item.get("money_left") or "").strip() or budget
    pay_rate = str(item.get("pay_rate") or "").strip() or rate
    if not money_left:
        m = re.search(r"(\$[\d.,]+[kKmM]?\s*(?:pool|left|budget)?)", summary, re.I)
        if m:
            money_left = m.group(1).strip()
    if not pay_rate:
        m = re.search(r"(\$[\d.,]+\s*/\s*[\d.,]*[kKmM]?\s*views?)", summary, re.I)
        if m:
            pay_rate = m.group(1).strip()

    is_new = False
    if age:
        if age.endswith(("m", "h")):
            is_new = True
        elif age.endswith("d"):
            try:
                is_new = int(re.sub(r"\D", "", age) or "99") <= 7
            except ValueError:
                is_new = False

    return {
        "money_left": money_left or summary or "Pool active",
        "pay_rate": pay_rate or ("Pool split by views" if "pool" in summary.lower() else "Per-view RPM"),
        "is_new_release": is_new,
    }


def categorize_url(url):
    low = url.lower()
    if "drive.google.com" in low or "dropbox.com" in low or "mega.nz" in low:
        return "drive"
    if "frame.io" in low or "://f.io/" in low:
        return "frameio"
    if "docs.google.com" in low:
        return "docs"
    if "notion.so" in low or "notion.site" in low:
        return "notion"
    if "youtube.com" in low or "youtu.be" in low:
        return "youtube"
    if "tiktok.com" in low:
        return "tiktok"
    if "instagram.com" in low:
        return "instagram"
    if any(low.endswith(ext) for ext in (".mp3", ".wav", ".m4a", ".aac")) or "soundcloud.com" in low or "spotify.com" in low:
        return "audio"
    if any(low.endswith(ext) for ext in (".png", ".webp", ".svg")) or "logo" in low or "overlay" in low:
        return "overlays"
    return "other"


def _is_importable_source_url(url, kind):
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower()
    path = p.path or ""
    if kind in ("frameio", "scout_example") or host in ("f.io", "frame.io", "next.frame.io", "app.frame.io"):
        return bool(path and path != "/")
    if kind == "youtube":
        if host == "youtu.be":
            return bool(re.match(r"^/[A-Za-z0-9_-]{11}(?:/|$)", path))
        if path == "/watch":
            v = (urllib.parse.parse_qs(p.query).get("v") or [None])[0]
            return bool(v and re.fullmatch(r"[A-Za-z0-9_-]{11}", v))
        return bool(re.match(r"^/(?:shorts|live|embed|v)/[A-Za-z0-9_-]{11}(?:/|$)", path))
    if kind == "tiktok":
        return bool(
            re.search(r"/@[A-Za-z0-9_.-]+/(?:video|photo)/\d+", path)
            or re.match(r"^/(?:t/[A-Za-z0-9_-]+|v/\d+)", path)
            or host in ("vm.tiktok.com", "vt.tiktok.com")
        )
    if kind == "instagram":
        return bool(re.match(r"^/(?:reel|reels|p)/[A-Za-z0-9_-]+", path))
    if kind == "drive":
        if "drive.google.com" in host:
            if re.search(r"/drive/folders/[A-Za-z0-9_-]{15,}", path):
                return False
            return bool(
                re.search(r"/file/d/[A-Za-z0-9_-]{15,}", path)
                or (urllib.parse.parse_qs(p.query).get("id") or [None])[0]
            )
        if "dropbox.com" in host:
            return any(path.lower().endswith(ext) for ext in (".mp4", ".mov", ".m4v"))
        return False
    return any(path.lower().endswith(ext) for ext in (".mp4", ".mov", ".m4v"))


def crawl_campaign_files(detail_payload):
    """Extract and categorize Drive, Frame.io, Docs, Notion, YouTube, TikTok, Instagram, Audio, and Overlay links."""
    texts = []
    data = detail_payload.get("data") or {}
    if data.get("description"):
        texts.append(str(data["description"]))
    for sec in data.get("instructions") or []:
        texts.extend(str(line) for line in (sec.get("lines") or []))
    for line in data.get("public_details") or []:
        texts.append(str(line))
    saved_obj = detail_payload.get("saved_instructions") or {}
    if saved_obj.get("text"):
        texts.append(str(saved_obj["text"]))
    for su in saved_obj.get("source_urls") or []:
        if su:
            texts.append(str(su))

    seen = set()
    files = []
    drive_folders = []
    frameio_shares = []
    for text in texts:
        for raw in URL_RE.findall(text):
            url = raw.rstrip(".,;:!)")
            if url in seen:
                continue
            seen.add(url)
            kind = categorize_url(url)
            parsed = urllib.parse.urlsplit(url)
            label = (parsed.netloc.replace("www.", "") + parsed.path[:36]).rstrip("/")
            m_folder = re.search(r"/drive/folders/([A-Za-z0-9_-]{15,})", parsed.path) if "drive.google.com" in (parsed.hostname or "").lower() else None
            if m_folder:
                drive_folders.append(m_folder.group(1))
            if kind == "frameio":
                frameio_shares.append(url)
                continue
            is_social_short = (
                (kind == "instagram" and bool(re.match(r"^/(?:reel|reels)/", parsed.path or "", re.I)))
                or (kind == "tiktok" and _is_importable_source_url(url, kind))
                or (kind == "youtube" and bool(re.match(r"^/shorts/", parsed.path or "", re.I)))
            )
            files.append({
                "url": url,
                "kind": kind,
                "role": "scout_example" if is_social_short else "master",
                "is_scout_example": is_social_short,
                "label": label or url,
                "importable": _is_importable_source_url(url, kind),
            })

    # Expand Frame.io shares (including nested folders) into individual master episodes + Scout example shorts
    if frameio_shares:
        from campaign_sources import _list_frameio_share_assets, _fmt_bytes
        expanded_frameio = []
        for f_url in frameio_shares[:3]:
            try:
                assets = _list_frameio_share_assets(f_url)
            except Exception:
                assets = []
            if assets:
                for ent in assets:
                    v_url = ent.get("view_url") or f_url
                    if v_url in seen:
                        continue
                    seen.add(v_url)
                    role = ent.get("role") or "master"
                    sz = _fmt_bytes(ent.get("filesize"))
                    suffix = f" ({sz})" if sz else ""
                    expanded_frameio.append({
                        "url": v_url,
                        "kind": "scout_example" if role == "scout_example" else "frameio",
                        "role": role,
                        "is_scout_example": role == "scout_example",
                        "asset_id": ent.get("asset_id"),
                        "folder_name": ent.get("folder_name") or "",
                        "filesize": ent.get("filesize") or 0,
                        "label": f"{ent['display_title']}{suffix}",
                        "importable": True,
                    })
            else:
                parsed = urllib.parse.urlsplit(f_url)
                label = (parsed.netloc.replace("www.", "") + parsed.path[:36]).rstrip("/")
                expanded_frameio.append({
                    "url": f_url,
                    "kind": "frameio",
                    "role": "master",
                    "label": label or f_url,
                    "importable": True,
                })
        # Masters sit at the front of the file list so 1-tap auto-pull picks full episodes first
        files = expanded_frameio + files

    # Expand public Google Drive folders so individual master videos & Scout example shorts are cleanly separated
    if drive_folders:
        try:
            from campaign_sources import _gdrive_folder_entries
            budget = {"folders": 0}
            drive_masters = []
            drive_examples = []
            added_videos = 0
            for fid in drive_folders[:3]:
                for ent in _gdrive_folder_entries(fid, budget=budget):
                    u = ent.get("url") or ""
                    if not u or u in seen:
                        continue
                    seen.add(u)
                    is_ex = bool(ent.get("is_scout_example") or ent.get("role") == "scout_example")
                    row = {
                        "url": u,
                        "kind": "scout_example" if is_ex else "drive",
                        "role": "scout_example" if is_ex else "master",
                        "is_scout_example": is_ex,
                        "folder_name": ent.get("folder_name") or "",
                        "label": ent.get("title") or ent.get("filename") or u,
                        "importable": True,
                    }
                    if is_ex:
                        drive_examples.append(row)
                    else:
                        drive_masters.append(row)
                    added_videos += 1
                    if added_videos >= 35:
                        break
                if added_videos >= 35:
                    break
            files = drive_masters + files + drive_examples
        except Exception:
            pass

    return files


def _clean_query(query, from_campaign_title=False):
    text = str(query or "").strip()
    if from_campaign_title:
        text = re.sub(
            r"\$[\d.,]+[kKmM]?|\b(pool|campaign|clipping|bounty|rewards?|paid)\b",
            " ",
            text,
            flags=re.I,
        )
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _query_tokens(query):
    raw = re.findall(r"[a-z0-9]+", str(query or "").lower())
    specific = [t for t in raw if (len(t) >= 2 or t.isdigit()) and t not in _STOP_WORDS]
    return specific or [t for t in raw if len(t) >= 2 or t.isdigit()]


def _token_matches(tokens, text):
    meaningful = [t for t in tokens if len(t) >= 2]
    if not meaningful:
        return True
    blob = str(text or "").lower()
    for tok in meaningful:
        stem = tok[:5] if len(tok) >= 6 else tok
        if stem in blob:
            return True
    return False


def _parse_yt_initial_data(page_text):
    m = re.search(r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", page_text, re.S)
    if not m:
        m = re.search(r'ytInitialData"\s*\]\s*=\s*(\{.*?\});', page_text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def _extract_yt_items(data, exclude_streamers=True, shorts_only=False, max_items=18):
    items = []
    seen = set()

    def add(vid, title, channel="", views="", duration="", published="", is_short=False):
        if not vid or vid in seen:
            return
        clean_title = " ".join(str(title or "").split()).strip()
        if not clean_title:
            return
        if shorts_only and not is_short:
            return
        if exclude_streamers and STREAMER_BLOCK_RE.search(f"{clean_title} {channel}"):
            return
        seen.add(vid)
        url = f"https://www.youtube.com/shorts/{vid}" if is_short else f"https://www.youtube.com/watch?v={vid}"
        parts = []
        if is_short:
            parts.append("YouTube Short")
        if channel:
            parts.append(channel)
        if views:
            parts.append(views)
        if duration and not is_short:
            parts.append(duration)
        if published and published not in views:
            parts.append(published)
        items.append({
            "source": "youtube",
            "format": "short" if is_short else "video",
            "title": clean_title[:120],
            "subtitle": " · ".join(parts) or ("YouTube Short" if is_short else "YouTube video"),
            "channel": channel,
            "views": views,
            "duration": "Short" if is_short else duration,
            "published": published,
            "url": url,
            "media_url": url,
            "thumbnail": f"https://i.ytimg.com/vi/{vid}/hq720.jpg",
            "thumbnail_fallbacks": [
                f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
            ],
        })

    def walk(node):
        if len(items) >= max_items:
            return
        if isinstance(node, dict):
            if "videoRenderer" in node:
                vr = node["videoRenderer"]
                vid = vr.get("videoId")
                title = "".join(x.get("text", "") for x in (vr.get("title", {}).get("runs") or [])) or vr.get("title", {}).get("simpleText", "")
                channel = "".join(x.get("text", "") for x in (vr.get("ownerText", {}).get("runs") or []))
                views = vr.get("shortViewCountText", {}).get("simpleText") or vr.get("viewCountText", {}).get("simpleText") or ""
                duration = vr.get("lengthText", {}).get("simpleText") or ""
                published = vr.get("publishedTimeText", {}).get("simpleText") or ""
                nav = (((vr.get("navigationEndpoint") or {}).get("commandMetadata") or {}).get("webCommandMetadata") or {}).get("url", "")
                is_short = "/shorts/" in nav
                add(vid, title, channel=channel, views=views, duration=duration, published=published, is_short=is_short)
            elif "shortsLockupViewModel" in node:
                sm = node["shortsLockupViewModel"]
                vid = ((sm.get("onTap") or {}).get("innertubeCommand") or {}).get("reelWatchEndpoint", {}).get("videoId")
                ov = sm.get("overlayMetadata") or {}
                title = (ov.get("primaryText") or {}).get("content", "")
                views = (ov.get("secondaryText") or {}).get("content", "")
                published = ""
                acc = str(sm.get("accessibilityText") or "")
                if acc:
                    if not views:
                        mv = re.search(r"([\d.,]+\s*(?:thousand|million|billion|[KMB])?\s*views?)", acc, re.I)
                        if mv:
                            views = mv.group(1).strip()
                    mp = re.search(r"(\d+\s+(?:second|minute|hour|day|week|month|year)s?\s+ago)", acc, re.I)
                    if mp:
                        published = mp.group(1).strip()
                add(vid, title, views=views, published=published, is_short=True)
            elif "reelItemRenderer" in node:
                rr = node["reelItemRenderer"]
                vid = rr.get("videoId")
                title = rr.get("headline", {}).get("simpleText") or ""
                views = rr.get("viewCountText", {}).get("simpleText") or ""
                add(vid, title, views=views, is_short=True)
            for v in node.values():
                if len(items) >= max_items:
                    break
                walk(v)
        elif isinstance(node, list):
            for v in node:
                if len(items) >= max_items:
                    break
                walk(v)

    walk(data)
    return items


def _yt_sort_sp(sort, shorts=False):
    sort = (sort or "relevant").strip().lower()
    if sort in ("views", "viral", "popular"):
        return "CAMSAhAB"
    if sort in ("recent", "new", "latest"):
        return "CAISAhAB"
    return "EgIYAQ==" if shorts else None


def _search_youtube(query, shorts=False, sort="relevant", exclude_streamers=True, max_items=16):
    try:
        q = f"{query} #shorts" if shorts and "#short" not in query.lower() else query
        params = {"search_query": q}
        sp = _yt_sort_sp(sort, shorts=shorts)
        if sp:
            params["sp"] = sp
        r = requests.get("https://www.youtube.com/results", params=params, headers=BROWSER_HEADERS, timeout=8)
        if not r.ok:
            return []
        data = _parse_yt_initial_data(r.text)
        if not data:
            return []
        # When sorting by views/recent, YouTube returns mixed videoRenderer items even for #shorts queries;
        # keep them instead of dropping everything with strict shorts_only=True.
        strict_shorts = bool(shorts and (sort or "relevant").strip().lower() not in ("views", "viral", "popular", "recent", "new", "latest"))
        return _extract_yt_items(
            data,
            exclude_streamers=exclude_streamers,
            shorts_only=strict_shorts,
            max_items=max_items,
        )
    except Exception:
        return []


def _parse_bing_tiktok_cards(page_text, tokens, exclude_streamers=True, seen=None, max_items=16):
    if seen is None:
        seen = set()
    items = []
    for raw in re.findall(r'vrhm="([^"]+)"', page_text):
        if len(items) >= max_items:
            break
        try:
            d = json.loads(html.unescape(raw))
        except Exception:
            continue
        murl = str(d.get("murl") or d.get("pgurl") or "").strip()
        if "tiktok.com/" not in murl.lower() or "/video/" not in murl.lower():
            continue
        if murl in seen:
            continue
        title = " ".join(str(d.get("vt") or "").split()).strip()
        if not title:
            continue
        m_handle = re.search(r"tiktok\.com/(@[A-Za-z0-9_.-]+)/video/(\d+)", murl, re.I)
        handle = m_handle.group(1) if m_handle else "TikTok"
        if exclude_streamers and STREAMER_BLOCK_RE.search(f"{title} {handle}"):
            continue
        if not _token_matches(tokens, f"{title} {handle}"):
            continue
        seen.add(murl)
        dur = str(d.get("du") or "").strip()
        thid = str(d.get("thid") or "").strip()
        thumb = f"https://tse1.mm.bing.net/th?id={urllib.parse.quote(thid)}&pid=Api&w=405&h=720&c=7&rs=1" if thid else ""
        parts = [handle]
        if dur:
            parts.append(dur)
        parts.append("TikTok")
        items.append({
            "source": "tiktok",
            "format": "short",
            "title": title[:120],
            "subtitle": " · ".join(parts),
            "channel": handle,
            "views": "",
            "duration": dur or "Short",
            "published": "",
            "url": murl,
            "media_url": murl,
            "thumbnail": thumb,
        })
    return items


def _search_tiktok(query, exclude_streamers=True, max_items=16):
    tokens = _query_tokens(query)
    seen = set()
    collected = []
    queries = [f"site:tiktok.com {query}", f"{query} tiktok"]
    if len(tokens) >= 3:
        short_q = " ".join(tokens[:2])
        queries.append(f"site:tiktok.com {short_q}")
    for q in queries:
        if len(collected) >= max_items:
            break
        try:
            r = requests.get(
                "https://www.bing.com/videos/search",
                params={"q": q, "mkt": "en-US", "setlang": "en-US", "cc": "US"},
                headers=BROWSER_HEADERS,
                timeout=8,
            )
            if not r.ok:
                continue
            batch = _parse_bing_tiktok_cards(
                r.text,
                tokens=tokens,
                exclude_streamers=exclude_streamers,
                seen=seen,
                max_items=max_items - len(collected),
            )
            collected.extend(batch)
            if len(collected) >= min(8, max_items):
                break
        except Exception:
            continue
    return collected


def _reddit_thumb(d):
    """Pick the best Reddit preview image (full preview > thumbnail), skipping placeholders."""
    try:
        images = ((d.get("preview") or {}).get("images") or [])
        if images:
            resolutions = images[0].get("resolutions") or []
            pick = next((r for r in resolutions if r.get("width", 0) >= 320), None) or images[0].get("source") or {}
            url = html.unescape(str(pick.get("url") or ""))
            if url.startswith("http"):
                return url
    except Exception:
        pass
    thumb = str(d.get("thumbnail") or "")
    return thumb if thumb.startswith("http") else ""


def _tiktok_oembed_thumb(url):
    try:
        r = requests.get("https://www.tiktok.com/oembed", params={"url": url}, headers=BROWSER_HEADERS, timeout=3)
        if r.ok:
            thumb = str(r.json().get("thumbnail_url") or "")
            return thumb if thumb.startswith("http") else ""
    except Exception:
        pass
    return ""


def _fill_missing_tiktok_thumbs(items):
    """Backfill blank TikTok thumbnails from TikTok's public oEmbed endpoint (concurrent, short timeout)."""
    missing = [it for it in items if it.get("source") == "tiktok" and not it.get("thumbnail")]
    if not missing:
        return
    with ThreadPoolExecutor(max_workers=6) as pool:
        for it, thumb in zip(missing, pool.map(lambda x: _tiktok_oembed_thumb(x["url"]), missing)):
            if thumb:
                it["thumbnail"] = thumb


def _search_reddit(query, sort="relevant", exclude_streamers=True, max_items=10):
    try:
        r_sort = "new" if sort in ("recent", "new", "latest") else "top"
        r = requests.get(
            "https://www.reddit.com/search.json",
            params={"q": query, "sort": r_sort, "t": "month", "limit": str(max_items)},
            headers={"User-Agent": "CutVeloStudioScout/2.0 (short-form reference search)"},
            timeout=4,
        )
        if not r.ok:
            return []
        results = []
        for child in (r.json().get("data") or {}).get("children") or []:
            d = child.get("data") or {}
            title = (d.get("title") or "").strip()
            url = (d.get("url") or "").strip()
            sub = d.get("subreddit_name_prefixed") or ""
            if not title or not url:
                continue
            if exclude_streamers and STREAMER_BLOCK_RE.search(f"{title} {sub} {url}"):
                continue
            results.append({
                "source": "reddit",
                "format": "post",
                "title": title[:120],
                "subtitle": f"{sub} · {d.get('score', 0)} upvotes",
                "channel": sub,
                "views": f"{d.get('score', 0)} upvotes",
                "duration": "",
                "published": "",
                "url": f"https://www.reddit.com{d.get('permalink', '')}" if d.get("permalink") else url,
                "media_url": url,
                "thumbnail": _reddit_thumb(d),
            })
            if len(results) >= max_items:
                break
        return results
    except Exception:
        return []


def _parse_platforms(platform):
    raw = str(platform or "all").strip().lower()
    if not raw or raw == "all":
        return {"youtube", "shorts", "tiktok", "reddit"}
    chosen = set()
    for part in re.split(r"[,\s]+", raw):
        if part in ("yt", "youtube", "youtube_videos"):
            chosen.add("youtube")
            if raw in ("yt", "youtube"):
                chosen.add("shorts")
        elif part in ("short", "shorts", "youtube_shorts", "yt_shorts"):
            chosen.add("shorts")
        elif part in ("tt", "tiktok"):
            chosen.add("tiktok")
        elif part in ("rd", "reddit"):
            chosen.add("reddit")
    return chosen or {"youtube", "shorts", "tiktok", "reddit"}


def scout_campaign_content(
    query,
    exclude_streamers=True,
    limit=24,
    platform="all",
    sort="relevant",
    from_campaign_title=False,
):
    """Concurrently search YouTube Shorts, TikTok, YouTube Videos, and Reddit for clip references & inspirations."""
    clean_q = _clean_query(query, from_campaign_title=from_campaign_title)
    if not clean_q:
        return []
    limit = max(6, min(50, int(limit or 24)))
    platforms = _parse_platforms(platform)
    per_bucket = max(8, min(25, (limit + 1) // max(1, min(3, len(platforms))) + 4))

    buckets = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {}
        if "shorts" in platforms:
            futures["shorts"] = pool.submit(_search_youtube, clean_q, True, sort, exclude_streamers, per_bucket)
        if "tiktok" in platforms:
            futures["tiktok"] = pool.submit(_search_tiktok, clean_q, exclude_streamers, per_bucket)
        if "youtube" in platforms:
            futures["youtube"] = pool.submit(_search_youtube, clean_q, False, sort, exclude_streamers, per_bucket)
        if "reddit" in platforms:
            futures["reddit"] = pool.submit(_search_reddit, clean_q, sort, exclude_streamers, min(10, per_bucket))
        for key, fut in futures.items():
            try:
                buckets[key] = fut.result(timeout=12) or []
            except Exception:
                buckets[key] = []

    # Round-robin interleave across active platforms for a balanced inspiration feed, deduplicating URLs.
    order = [k for k in ("shorts", "tiktok", "youtube", "reddit") if buckets.get(k)]
    results = []
    seen_urls = set()
    idx = 0
    while len(results) < limit and order:
        progressed = False
        for key in list(order):
            arr = buckets[key]
            while arr and arr[0]["url"] in seen_urls:
                arr.pop(0)
            if not arr:
                order.remove(key)
                continue
            item = arr.pop(0)
            seen_urls.add(item["url"])
            results.append(item)
            progressed = True
            if len(results) >= limit:
                break
        if not progressed:
            break
        idx += 1

    results = results[:limit]
    try:
        _fill_missing_tiktok_thumbs(results)
    except Exception:
        pass
    return results


_SCOUT_REF_CACHE = {}
_SCOUT_REF_TTL = 1800.0


def _derive_scout_query(query="", campaign=None, filename=""):
    raw = str(query or "").strip()
    if raw:
        q = _clean_query(raw, from_campaign_title=False)
        return re.sub(r"\s+[x×]\s+", " ", q, flags=re.I).strip()
    if isinstance(campaign, dict) and campaign.get("title"):
        q = _clean_query(campaign.get("title", ""), from_campaign_title=True)
        q = re.sub(r"\s+[x×]\s+", " ", q, flags=re.I).strip()
        if q:
            return q
    if filename:
        stem = re.sub(r"\.[a-z0-9]{2,5}$", "", str(filename), flags=re.I)
        stem = re.sub(r"\b(?:raw|fast|h264|1080p|60fps|clip\d*|v\d+[a-z]?)\b", " ", stem, flags=re.I)
        stem = re.sub(r"[_\-]+", " ", stem)
        q = _clean_query(stem, from_campaign_title=False)
        q = re.sub(r"\s+[x×]\s+", " ", q, flags=re.I).strip()
        if q:
            return q
    return ""


def parse_view_count(views_text):
    """Parse view count text like '4.2M views', '16 thousand views', '850K views', '14,200 views' into an integer."""
    raw = str(views_text or "").strip().lower().replace(",", "")
    if not raw:
        return 0
    m = re.search(r"(\d+(?:\.\d+)?)\s*(thousand|million|billion|[kmb])?\b", raw)
    if not m:
        return 0
    val = float(m.group(1))
    suffix = m.group(2) or ""
    mult = {
        "k": 1_000,
        "thousand": 1_000,
        "m": 1_000_000,
        "million": 1_000_000,
        "b": 1_000_000_000,
        "billion": 1_000_000_000,
    }.get(suffix, 1)
    return int(round(val * mult))


_RETENTION_PATTERN_RULES = (
    (
        "climax_cold_open",
        "Climax Cold-Open Flash (flash the wildest 1.3s spectacle/chaos frame at 0.0s before the setup)",
        re.compile(r"\b(flamethrower|katana|sword|explod|liquid nitrogen|giant|smash|fail|insane|crazy|destroy|dunk|fire|burn|crash|broke|shock|wtf)\b", re.I),
    ),
    (
        "curiosity_open_loop",
        "Curiosity Open Loop (withhold the punchline in the opening 2s so viewers watch to the payoff)",
        re.compile(r"\b(wait until|never|secret|what happens|didn'?t know|found|hidden|how|why|you won'?t|until the end)\b|\?", re.I),
    ),
    (
        "reaction_verdict",
        "Reaction / Verdict Payoff (fast setup -> genuine surprise/taste-test/verdict reaction)",
        re.compile(r"\b(rates?|tries?|tried|react|verdict|review|honest|tastes?|first time|vs\.?)\b", re.I),
    ),
    (
        "pov_meme_contrast",
        "POV / Comedic Contrast (3rd-person meme framing: 'BRO REALLY...', 'POV:', 'WHEN HE...')",
        re.compile(r"\b(pov|bro|he really|when you|only in|actually|no way|caught|refused)\b", re.I),
    ),
    (
        "stakes_numbers",
        "Concrete Stakes / Big Numbers (anchor viewer dopamine with an exact dollar/count/timer stake)",
        re.compile(r"\$\d+|\b\d+\s*(?:k|m|more|hours?|mins?|seconds?|days?|million|thousand|dollars?|nuggets?|shots?)\b|\bworld'?s first\b", re.I),
    ),
)


def extract_viral_patterns(refs):
    """Analyze top-performing scouted clips to identify the winning viral retention formats."""
    counts = {}
    labels = {}
    for key, label, _ in _RETENTION_PATTERN_RULES:
        counts[key] = 0
        labels[key] = label
    for r in refs or []:
        title = str(r.get("title") or "")
        weight = 2.5 if int(r.get("view_count") or 0) >= 100_000 else 1.0
        for key, _, pat in _RETENTION_PATTERN_RULES:
            if pat.search(title):
                counts[key] += weight
    ranked = sorted(
        [(k, v) for k, v in counts.items() if v > 0],
        key=lambda kv: kv[1],
        reverse=True,
    )
    if not ranked:
        return [
            {"id": "climax_cold_open", "label": labels["climax_cold_open"]},
            {"id": "curiosity_open_loop", "label": labels["curiosity_open_loop"]},
        ]
    return [{"id": k, "label": labels[k], "weight": round(v, 1)} for k, v in ranked[:3]]


def _parse_duration_sec(raw_val) -> float | None:
    """Parse duration like 45, '0:48', '1:12', or '48s' into seconds (3..300s short-form range)."""
    if isinstance(raw_val, (int, float)) and 3.0 <= float(raw_val) <= 300.0:
        return round(float(raw_val), 1)
    txt = str(raw_val or "").strip().lower()
    if not txt:
        return None
    m_col = re.match(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$", txt)
    if m_col:
        h = int(m_col.group(1) or 0)
        mn = int(m_col.group(2) or 0)
        sc = int(m_col.group(3) or 0)
        tot = h * 3600 + mn * 60 + sc
        return float(tot) if 3 <= tot <= 300 else None
    m_sec = re.match(r"^(\d+(?:\.\d+)?)\s*s(?:ec)?$", txt)
    if m_sec:
        v = float(m_sec.group(1))
        return round(v, 1) if 3.0 <= v <= 300.0 else None
    return None


def _fmt_views_compact(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}K"
    return str(n)


def build_scout_playbook(refs: list[dict], query: str = "") -> dict:
    """Analyze scouted viral outliers to extract actionable winning duration band, story angles,
    thematic keywords, saturated topics to avoid, and recommended framing style."""
    if not refs:
        return {
            "duration_band": None,
            "dominant_angles": [],
            "angle_keywords": [],
            "recommended_framing": "auto",
            "summary": "",
        }

    # 1. Winning duration band from scouted hits that carry duration metadata
    durs = sorted(
        float(r["duration_sec"])
        for r in refs
        if isinstance(r.get("duration_sec"), (int, float)) and 5.0 <= float(r["duration_sec"]) <= 180.0
    )
    duration_band = None
    if durs:
        n_d = len(durs)
        med = durs[n_d // 2]
        p25 = durs[max(0, int(n_d * 0.25))]
        p75 = durs[min(n_d - 1, int(n_d * 0.75))]
        duration_band = {
            "median_sec": round(med, 1),
            "p25_sec": round(p25, 1),
            "p75_sec": round(p75, 1),
            "samples": n_d,
        }

    # 2. Classify winning storytelling angles across outlier titles
    angle_rules = [
        ("Contrarian Insight", r"\b(?:truth|lie|wrong|myth|secret|nobody|actually|stop|never|why|mistake|real\s+reason|trap)\b"),
        ("Personal Story / Confession", r"\b(?:admits?|confess|broke|regret|story|almost|quit|lost|saved|changed\s+my\s+life|emotional|cried|honest)\b"),
        ("Debate / Tension", r"\b(?:vs\.?|debate|argue|confront|calls?\s+out|roast|exposed|heated|pushback|disagree|destroyed)\b"),
        ("Tactical Rule / Mental Model", r"\b(?:rule|habit|how\s+to|formula|framework|mindset|psychology|brain|advice|lesson|millionaire|rich)\b"),
        ("Comedy / Reaction", r"\b(?:funny|hilarious|laugh|reacts?|prank|awkward|caught|wild|unhinged|bro)\b"),
    ]
    angle_scores: dict[str, float] = {}
    for r in refs:
        t = str(r.get("title") or "")
        w = 2.0 if int(r.get("view_count") or 0) >= 100_000 else 1.0
        for label, pat in angle_rules:
            if re.search(pat, t, re.I):
                angle_scores[label] = angle_scores.get(label, 0.0) + w
    dominant_angles = [lbl for lbl, _ in sorted(angle_scores.items(), key=lambda kv: -kv[1])[:3]]

    # 3. Extract high-signal thematic keywords (excluding generic boilerplate)
    stop = {
        "the", "and", "for", "that", "this", "with", "from", "your", "have", "what", "when", "where",
        "about", "into", "they", "them", "their", "been", "just", "like", "more", "most", "very",
        "shorts", "short", "tiktok", "viral", "clip", "clips", "edit", "edits", "video", "youtube",
        "reel", "reels", "podcast", "episode", "full", "part", "watch", "official", "best", "moments",
    }
    kw_counts: dict[str, float] = {}
    for r in refs[:10]:
        w = 2.0 if int(r.get("view_count") or 0) >= 100_000 else 1.0
        for tok in re.findall(r"[a-zA-Z]{4,}", str(r.get("title") or "").casefold()):
            if tok in stop:
                continue
            kw_counts[tok] = kw_counts.get(tok, 0.0) + w
    angle_keywords = [k for k, _ in sorted(kw_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]]

    # 4. Recommend framing style
    all_blob = f"{query} " + " ".join(str(r.get("title") or "") + " " + str(r.get("channel") or "") for r in refs[:8])
    is_pod = bool(re.search(r"\b(?:podcast|interview|diary|rogan|huberman|wisdom|talk|guest|host|episode|ep\d+|founder|ceo)\b", all_blob, re.I))
    rec_framing = "podcast_hybrid" if is_pod else "auto"

    # 5. Crisp 1-line summary for iOS Studio badge
    top_v = max((int(r.get("view_count") or 0) for r in refs), default=0)
    parts = [f"{len(refs)} viral refs"]
    if top_v >= 1_000:
        parts.append(f"top {_fmt_views_compact(top_v)} views")
    if dominant_angles:
        parts.append(" & ".join(dominant_angles[:2]))
    if duration_band:
        parts.append(f"~{int(round(duration_band['median_sec']))}s avg")
    return {
        "duration_band": duration_band,
        "dominant_angles": dominant_angles,
        "angle_keywords": angle_keywords,
        "recommended_framing": rec_framing,
        "summary": " · ".join(parts),
    }


def scout_viral_references(query="", campaign=None, filename="", limit=10):
    """Scout v3: concurrently fetch viral view-count outliers + fresh Shorts/TikToks, rank by real views,
    and build a structured Scout Playbook (winning angles, duration band, framing, anti-duplicate guard)."""
    import math
    import time

    q = _derive_scout_query(query=query, campaign=campaign, filename=filename)
    if not q:
        return {
            "query": "",
            "version": 3,
            "items": [],
            "patterns": [],
            "playbook": build_scout_playbook([], ""),
            "top_views": 0,
            "prompt_block": "",
        }

    cache_key = f"v3:{q.casefold()}"
    now = time.time()
    cached = _SCOUT_REF_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _SCOUT_REF_TTL:
        return cached[1]

    raw = []
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_viral = pool.submit(
                scout_campaign_content,
                q,
                False,
                max(14, limit + 4),
                "shorts",
                "views",
                False,
            )
            f_fresh = pool.submit(
                scout_campaign_content,
                q,
                False,
                max(16, limit + 6),
                "shorts,tiktok",
                "relevant",
                False,
            )
            try:
                raw.extend(f_viral.result(timeout=12) or [])
            except Exception:
                pass
            try:
                raw.extend(f_fresh.result(timeout=12) or [])
            except Exception:
                pass
    except Exception:
        raw = []

    q_terms = [t.casefold() for t in re.findall(r"[a-z0-9]{3,}", q)]
    scored = []
    seen_titles = set()
    for it in raw or []:
        title = " ".join(str(it.get("title") or "").split()).strip()
        if not title or len(title) < 6:
            continue
        key = re.sub(r"\W+", "", title.casefold())
        if not key or key in seen_titles:
            continue
        seen_titles.add(key)
        blob = (title + " " + str(it.get("channel") or "")).casefold()
        blob_compact = re.sub(r"\s+", "", blob)
        term_hits = 0
        for t in q_terms:
            stem = t[:-1] if len(t) >= 5 and t.endswith("s") else t
            if t in blob or stem in blob or t in blob_compact:
                term_hits += 1
        views_txt = str(it.get("views") or "").strip()
        view_count = parse_view_count(views_txt)
        dur_sec = _parse_duration_sec(it.get("duration_sec") or it.get("duration") or it.get("duration_text"))
        is_short = str(it.get("format") or "").lower() == "short" or str(it.get("source") or "").lower() == "tiktok"
        log_views = math.log10(max(10, view_count)) if view_count > 0 else 1.8
        outlier_bonus = 6.0 if view_count >= 1_000_000 else (3.5 if view_count >= 100_000 else (1.5 if view_count >= 10_000 else 0.0))
        base_score = term_hits * 9.5 + log_views * 3.0 + outlier_bonus + (2.0 if is_short else 0.0)
        # Heavily penalize off-topic high-view Shorts that matched zero query keywords
        if q_terms and term_hits == 0:
            base_score *= 0.20
        viral_score = round(base_score, 2)
        scored.append((
            viral_score,
            {
                "title": title[:110],
                "platform": str(it.get("source") or it.get("platform") or "shorts"),
                "views": views_txt,
                "view_count": view_count,
                "duration_sec": dur_sec,
                "viral_score": viral_score,
                "term_hits": term_hits,
                "channel": str(it.get("channel") or "").strip()[:60],
                "url": str(it.get("url") or "").strip(),
                "thumbnail": str(it.get("thumbnail") or "").strip(),
                "thumbnail_fallbacks": list(it.get("thumbnail_fallbacks") or [])[:2],
            },
        ))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    refs = [item for _, item in scored[:limit]]
    patterns = extract_viral_patterns(refs)
    playbook = build_scout_playbook(refs, query=q)
    top_views = max((int(r.get("view_count") or 0) for r in refs), default=0)

    if refs:
        lines = []
        for r in refs[:8]:
            tier = "OUTLIER" if r.get("view_count", 0) >= 100_000 else "REF"
            dur_tag = f" | {int(round(r['duration_sec']))}s" if r.get("duration_sec") else ""
            meta = f"{tier} | {r['platform']} | {r['views']}{dur_tag}" if r["views"] else f"{tier} | {r['platform']}{dur_tag}"
            lines.append(f"- [{meta}] {r['title']}")
        pattern_lines = "\n".join(f"  * {p['label']}" for p in patterns)
        angles_line = ", ".join(playbook["dominant_angles"]) if playbook["dominant_angles"] else "High-meaning story & original insight"
        dur_line = ""
        if playbook.get("duration_band"):
            db = playbook["duration_band"]
            dur_line = f"- Winning clip length in this niche: ~{int(round(db['median_sec']))}s median (range {int(round(db['p25_sec']))}–{int(round(db['p75_sec']))}s).\n"
        prompt_block = (
            f"\nSCOUT v3 VIRAL PLAYBOOK (live viral outliers for \"{q}\"):\n"
            + "\n".join(lines)
            + f"\nWINNING STORY ANGLES IN THIS NICHE: {angles_line}\n"
            + dur_line
            + "OBSERVED FORMAT PATTERNS:\n"
            + pattern_lines
            + "\nSCOUT v3 ENFORCEMENT:\n"
            "1. Match the winning STORYTELLING DEPTH & ANGLE above (meaningful insights, confessions, tension, or sharp reframes — NOT empty buzzwords).\n"
            "2. NEVER pick a moment/topic that duplicates any reference clip already posted above — find FRESH, UNCLIPPED gems.\n"
            "3. NEVER copy or lightly reword any reference title above — write 100% original hooks rooted in the clip's true idea.\n"
        )
    else:
        prompt_block = ""

    payload = {
        "query": q,
        "version": 3,
        "items": refs,
        "patterns": patterns,
        "playbook": playbook,
        "top_views": top_views,
        "prompt_block": prompt_block,
    }
    _SCOUT_REF_CACHE[cache_key] = (now, payload)
    if len(_SCOUT_REF_CACHE) > 40:
        oldest = min(_SCOUT_REF_CACHE, key=lambda k: _SCOUT_REF_CACHE[k][0])
        _SCOUT_REF_CACHE.pop(oldest, None)
    return payload


_SCOUT_VISUAL_CACHE: dict[str, tuple[float, dict]] = {}
_SCOUT_VISUAL_TTL = 24 * 3600


def _download_reference_thumb(item: dict, timeout: float = 4.5):
    """Download a single Scout reference thumbnail (trying primary + fallback URLs) and return PIL RGB Image."""
    from io import BytesIO
    from PIL import Image

    urls: list[str] = []
    if item.get("thumbnail"):
        urls.append(str(item["thumbnail"]).strip())
    for fb in (item.get("thumbnail_fallbacks") or []):
        if fb and str(fb).strip() not in urls:
            urls.append(str(fb).strip())
    # Derive standard YouTube hqdefault fallback from watch/shorts URL if thumbnail missing
    raw_url = str(item.get("url") or "")
    m_yt = re.search(r"(?:v=|/shorts/|youtu\.be/)([A-Za-z0-9_-]{11})", raw_url)
    if m_yt:
        vid = m_yt.group(1)
        for cand_u in (f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"):
            if cand_u not in urls:
                urls.append(cand_u)

    for u in urls[:3]:
        if not u.startswith(("https://", "http://")):
            continue
        try:
            r = requests.get(u, headers={"User-Agent": BROWSER_UA}, timeout=timeout)
            if r.status_code != 200 or len(r.content) < 1200 or len(r.content) > 2_500_000:
                continue
            with Image.open(BytesIO(r.content)) as im:
                rgb = im.convert("RGB")
                if rgb.width >= 120 and rgb.height >= 90:
                    return rgb
        except Exception:
            continue
    return None


def build_scout_visual_reference_sheet(
    scout_refs: dict | None,
    *,
    query: str = "",
    max_refs: int = 4,
    cache_dir: str | None = None,
) -> dict | None:
    """Retrieve real thumbnails from top matched Scout viral clips and stitch them into a compact
    2x2 visual grounding sheet for Gemini Vision (entity face/appearance + viral framing reference).

    Returns dict {"label", "mime_type", "b64", "ref_count", "ref_titles", "query"} or None.
    """
    import base64
    import hashlib
    import math
    import time
    from io import BytesIO
    from pathlib import Path
    from PIL import Image, ImageDraw, ImageOps

    if not isinstance(scout_refs, dict):
        return None
    q = str(query or scout_refs.get("query") or "").strip()
    raw_items = list(scout_refs.get("items") or [])
    if not raw_items:
        return None

    # Only ground visually on items that actually matched the query keywords
    has_hit_field = any("term_hits" in it for it in raw_items if isinstance(it, dict))
    matched = [
        it for it in raw_items
        if isinstance(it, dict) and (not has_hit_field or int(it.get("term_hits") or 0) > 0)
    ]
    if not matched:
        return None

    candidates = matched[: max(1, min(6, int(max_refs or 4))) + 2]
    cache_sig = hashlib.sha1(
        (q.lower() + "|" + "|".join(str(c.get("url") or c.get("title") or "") for c in candidates[:max_refs])).encode("utf-8")
    ).hexdigest()[:16]

    now = time.time()
    cached = _SCOUT_VISUAL_CACHE.get(cache_sig)
    if cached and (now - cached[0]) < _SCOUT_VISUAL_TTL:
        return dict(cached[1])

    disk_path = None
    if cache_dir:
        try:
            cdir = Path(cache_dir)
            cdir.mkdir(parents=True, exist_ok=True)
            disk_path = cdir / f"scout_vref_{cache_sig}.json"
            if disk_path.is_file() and (now - disk_path.stat().st_mtime) < _SCOUT_VISUAL_TTL:
                loaded = json.loads(disk_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("b64"):
                    _SCOUT_VISUAL_CACHE[cache_sig] = (now, loaded)
                    return dict(loaded)
        except Exception:
            disk_path = None

    downloaded: list[tuple[dict, object]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [(item, pool.submit(_download_reference_thumb, item)) for item in candidates]
        for item, fut in futs:
            if len(downloaded) >= max_refs:
                break
            try:
                im = fut.result(timeout=6.0)
            except Exception:
                im = None
            if im is not None:
                downloaded.append((item, im))

    if not downloaded:
        return None

    tw, th = 240, 144
    cols = 2
    rows = max(1, math.ceil(len(downloaded) / cols))
    canvas = Image.new("RGB", (cols * tw, rows * th), (11, 15, 13))
    draw = ImageDraw.Draw(canvas)
    ref_titles: list[str] = []

    for idx, (item, im) in enumerate(downloaded, start=1):
        resized = ImageOps.fit(im, (tw, th), method=Image.Resampling.BILINEAR, centering=(0.5, 0.25))
        gx, gy = ((idx - 1) % cols) * tw, ((idx - 1) // cols) * th
        canvas.paste(resized, (gx, gy))
        chan = str(item.get("channel") or "").strip()[:18]
        tag = f"REF{idx}" + (f" · {chan}" if chan else "")
        draw.rectangle([gx + 3, gy + 3, gx + min(tw - 6, len(tag) * 7 + 14), gy + 22], fill=(0, 0, 0))
        draw.text((gx + 7, gy + 6), tag[:28], fill=(255, 224, 102))
        ref_titles.append(str(item.get("title") or "").strip()[:90])

    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=78)
    result = {
        "label": f"SCOUT VISUAL REFERENCE SHEET ({len(downloaded)} real retrieved viral clips for '{q}' — REF1..REF{len(downloaded)}):",
        "mime_type": "image/jpeg",
        "b64": base64.b64encode(buf.getvalue()).decode("ascii"),
        "ref_count": len(downloaded),
        "ref_titles": ref_titles,
        "query": q,
    }

    _SCOUT_VISUAL_CACHE[cache_sig] = (now, result)
    if len(_SCOUT_VISUAL_CACHE) > 32:
        oldest = min(_SCOUT_VISUAL_CACHE, key=lambda k: _SCOUT_VISUAL_CACHE[k][0])
        _SCOUT_VISUAL_CACHE.pop(oldest, None)
    if disk_path is not None:
        try:
            disk_path.write_text(json.dumps(result), encoding="utf-8")
        except Exception:
            pass
    return result




