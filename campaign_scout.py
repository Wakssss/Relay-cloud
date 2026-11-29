"""Campaign Source Files Crawler, Financials Parser, and Content Scout (YouTube + Reddit, No Streamers)."""

import re
import urllib.parse
import requests

URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.I)

STREAMER_BLOCK_RE = re.compile(
    r"\b(twitch|kick\.com|livestream|live\s*stream|full\s*vod|just\s*chatting|irl\s*stream|streamer|kai\s*cenat|ishowspeed|adin\s*ross|xqc|jynxzi)\b",
    re.I,
)


def parse_campaign_financials(item):
    """Extract separated money_left, pay_rate, and is_new_release fields from a campaign listing."""
    summary = str(item.get("listing_summary") or "").replace("\u2066", "").replace("\u2069", "").strip()
    rate = str(item.get("rate") or "").strip()
    budget = str(item.get("budget_display") or "").strip()
    age = str(item.get("listed_age") or "").strip().lower()

    money_left = budget
    pay_rate = rate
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
    if "docs.google.com" in low:
        return "docs"
    if "notion.so" in low or "notion.site" in low:
        return "notion"
    if "youtube.com" in low or "youtu.be" in low:
        return "youtube"
    if any(low.endswith(ext) for ext in (".mp3", ".wav", ".m4a", ".aac")) or "soundcloud.com" in low or "spotify.com" in low:
        return "audio"
    if any(low.endswith(ext) for ext in (".png", ".webp", ".svg")) or "logo" in low or "overlay" in low:
        return "overlays"
    return "other"


def crawl_campaign_files(detail_payload):
    """Extract and categorize Drive, Docs, Notion, YouTube, Audio, and Overlay links from campaign details."""
    texts = []
    data = detail_payload.get("data") or {}
    if data.get("description"):
        texts.append(str(data["description"]))
    for sec in data.get("instructions") or []:
        texts.extend(str(line) for line in (sec.get("lines") or []))
    for line in data.get("public_details") or []:
        texts.append(str(line))
    saved = (detail_payload.get("saved_instructions") or {}).get("text")
    if saved:
        texts.append(str(saved))

    seen = set()
    files = []
    for text in texts:
        for raw in URL_RE.findall(text):
            url = raw.rstrip(".,;:!)")
            if url in seen:
                continue
            seen.add(url)
            kind = categorize_url(url)
            parsed = urllib.parse.urlsplit(url)
            label = (parsed.netloc.replace("www.", "") + parsed.path[:36]).rstrip("/")
            files.append({
                "url": url,
                "kind": kind,
                "label": label or url,
                "importable": kind in ("youtube", "audio", "overlays", "drive"),
            })
    return files


def scout_campaign_content(query, exclude_streamers=True, limit=12):
    """Search Reddit + YouTube public feeds for relevant non-streamer source clips & ideas."""
    clean_q = re.sub(r"\$[\d.,]+[kKmM]?|\b(pool|campaign|clip|clipping|bounty|rewards?)\b", " ", str(query or ""), flags=re.I)
    clean_q = re.sub(r"\s+", " ", clean_q).strip()
    if not clean_q:
        return []

    results = []
    headers = {"User-Agent": "RelayStudioScout/1.0 (+https://relay-creator-studio.web.app)"}

    # 1. Reddit public JSON search
    try:
        r = requests.get(
            "https://www.reddit.com/search.json",
            params={"q": clean_q, "sort": "top", "t": "month", "limit": str(limit)},
            headers=headers,
            timeout=8,
        )
        if r.ok:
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
                    "title": title[:110],
                    "subtitle": f"{sub} · {d.get('score', 0)} upvotes",
                    "url": f"https://www.reddit.com{d.get('permalink', '')}" if d.get("permalink") else url,
                    "media_url": url,
                    "thumbnail": d.get("thumbnail") if str(d.get("thumbnail", "")).startswith("http") else "",
                })
    except Exception:
        pass

    # 2. YouTube public search scrape (lightweight ytInitialData title/videoId scan)
    try:
        yt_q = f"{clean_q} highlights -livestream -vod" if exclude_streamers else clean_q
        r = requests.get(
            "https://www.youtube.com/results",
            params={"search_query": yt_q},
            headers=headers,
            timeout=8,
        )
        if r.ok:
            matches = re.findall(
                r'"videoId":"([a-zA-Z0-9_-]{11})".{0,400}?"title":\{"runs":\[\{"text":"([^"]{4,120})"',
                r.text,
            )
            seen_ids = set()
            for vid, raw_title in matches:
                if vid in seen_ids:
                    continue
                title = raw_title.encode("utf-8").decode("unicode_escape", errors="ignore")
                if exclude_streamers and STREAMER_BLOCK_RE.search(title):
                    continue
                seen_ids.add(vid)
                results.append({
                    "source": "youtube",
                    "title": title[:110],
                    "subtitle": "YouTube video",
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "media_url": f"https://www.youtube.com/watch?v={vid}",
                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                })
                if len(seen_ids) >= max(4, limit // 2):
                    break
    except Exception:
        pass

    return results[:limit]
