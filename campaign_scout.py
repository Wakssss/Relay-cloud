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
        return "footage"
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
    """Extract and categorize Drive, Docs, Notion, YouTube, TikTok, Instagram, Audio, and Overlay links from campaign details."""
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
            files.append({
                "url": url,
                "kind": kind,
                "label": label or url,
                "importable": _is_importable_source_url(url, kind),
            })

    # Expand public Google Drive folders so individual source MP4/MOV files have 1-tap Import buttons
    if drive_folders:
        try:
            from campaign_sources import _gdrive_folder_entries
            budget = {"folders": 0}
            added_videos = 0
            for fid in drive_folders[:3]:
                for ent in _gdrive_folder_entries(fid, budget=budget):
                    u = ent.get("url") or ""
                    if not u or u in seen:
                        continue
                    seen.add(u)
                    files.append({
                        "url": u,
                        "kind": "drive",
                        "label": ent.get("title") or ent.get("filename") or u,
                        "importable": True,
                    })
                    added_videos += 1
                    if added_videos >= 25:
                        break
                if added_videos >= 25:
                    break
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
                add(vid, title, views=views, is_short=True)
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
        return _extract_yt_items(
            data,
            exclude_streamers=exclude_streamers,
            shorts_only=shorts,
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
            headers={"User-Agent": "RelayStudioScout/2.0 (short-form reference search)"},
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


def scout_viral_references(query="", campaign=None, filename="", limit=10):
    """Automatically scout live high-performing Shorts & TikToks as viral references and anti-duplicate guards."""
    import time

    q = _derive_scout_query(query=query, campaign=campaign, filename=filename)
    if not q:
        return {"query": "", "items": [], "prompt_block": ""}

    cache_key = q.casefold()
    now = time.time()
    cached = _SCOUT_REF_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _SCOUT_REF_TTL:
        return cached[1]

    try:
        raw = scout_campaign_content(
            q,
            exclude_streamers=False,
            limit=max(18, limit + 8),
            platform="shorts,tiktok",
            sort="relevant",
            from_campaign_title=False,
        )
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
        term_hits = sum(1 for t in q_terms if t in blob)
        views_txt = str(it.get("views") or "").strip()
        has_views = 1 if views_txt else 0
        scored.append((
            term_hits * 3 + has_views * 2,
            {
                "title": title[:110],
                "platform": str(it.get("source") or it.get("platform") or "shorts"),
                "views": views_txt,
                "channel": str(it.get("channel") or "").strip()[:60],
                "url": str(it.get("url") or "").strip(),
            },
        ))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    refs = [item for _, item in scored[:limit]]

    if refs:
        lines = []
        for r in refs[:8]:
            meta = f"{r['platform']} | {r['views']}" if r["views"] else r["platform"]
            lines.append(f"- [{meta}] {r['title']}")
        prompt_block = (
            f"\nLIVE VIRAL SCOUT REFERENCES (top-performing Shorts & TikToks for \"{q}\"):\n"
            + "\n".join(lines)
            + "\nSCOUT REFERENCE ENFORCEMENT:\n"
            "1. Model the pacing, curiosity gap, and 2-second hook punch working in these top clips.\n"
            "2. NEVER pick a moment/topic that duplicates any reference clip already posted above — choose FRESH, UNIQUE moments.\n"
            "3. NEVER copy or lightly reword any reference title/caption above — write 100% original hooks & captions.\n"
        )
    else:
        prompt_block = ""

    payload = {"query": q, "items": refs, "prompt_block": prompt_block}
    _SCOUT_REF_CACHE[cache_key] = (now, payload)
    if len(_SCOUT_REF_CACHE) > 40:
        oldest = min(_SCOUT_REF_CACHE, key=lambda k: _SCOUT_REF_CACHE[k][0])
        _SCOUT_REF_CACHE.pop(oldest, None)
    return payload


