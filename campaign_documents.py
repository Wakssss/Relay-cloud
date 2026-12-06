"""Read complete supplied documents and public campaign brief links (Google Docs, Drive, Notion, PDF, TXT)."""
from html.parser import HTMLParser
import io
import ipaddress
from pathlib import Path
import re
import socket
from urllib.parse import parse_qs, urljoin, urlsplit
import requests

BRIEF_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
RESOURCE_URL_RE = re.compile(r"https://[^\s)\]\"'<>]+", re.IGNORECASE)


def _extract_pdf_links(reader):
    links = []
    seen = set()
    for page in reader.pages:
        try:
            annots = page.get("/Annots") or []
            for ref in annots:
                obj = ref.get_object() if hasattr(ref, "get_object") else ref
                action = obj.get("/A") if isinstance(obj, dict) else None
                if action and hasattr(action, "get_object"):
                    action = action.get_object()
                uri = str(action.get("/URI") or "").strip() if isinstance(action, dict) else ""
                if uri.lower().startswith("https://") and uri not in seen:
                    seen.add(uri)
                    links.append(uri)
        except Exception:
            continue
    return links


def extract(filename, payload):
    if len(payload) > 20 * 1024**2:
        raise ValueError("Rules file exceeds 20 MB. Split it into complete smaller documents.")
    suffix = Path(filename or "").suffix.lower()
    extra_links = []
    if suffix in (".txt", ".md"):
        try:
            text = payload.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError("Save the complete text file as UTF-8.") from None
    elif suffix == ".pdf":
        from pypdf import PdfReader
        try:
            reader = PdfReader(io.BytesIO(payload))
            if reader.is_encrypted:
                raise ValueError("Encrypted PDF: provide an unlocked copy.")
            if len(reader.pages) > 1000:
                raise ValueError("PDF exceeds 1,000 pages. Split into complete documents.")
            pages = []
            for n, page in enumerate(reader.pages, 1):
                value = page.extract_text() or ""
                if not value.strip():
                    raise ValueError(
                        f"PDF page {n} has no readable text. Provide OCR/text for every page, including image-based rules."
                    )
                pages.append(f"PAGE {n}\n" + value)
            text = "\n\n".join(pages)
            extra_links = _extract_pdf_links(reader)
        except ValueError:
            raise
        except Exception:
            raise ValueError("Could not read every PDF page. Provide a text/OCR copy.") from None
    else:
        raise ValueError(
            "Use a complete TXT, Markdown or text PDF document. Export Notion to PDF/text, or paste the full page and its linked rules."
        )
    if not text.strip() or "\x00" in text:
        raise ValueError("Document has no usable rules text.")
    missing_links = [u for u in extra_links if u not in text]
    if missing_links:
        text = text.rstrip() + "\n\nLINKED RESOURCES:\n" + "\n".join(missing_links[:40])
    if len(text) > 200000:
        raise ValueError("Rules exceed 200,000 characters. Nothing was truncated; split and review the documents.")
    return text


def _unwrap_google_redirect(href):
    try:
        p = urlsplit(href)
        if (p.hostname or "").lower() in ("www.google.com", "google.com") and p.path == "/url":
            q = (parse_qs(p.query).get("q") or parse_qs(p.query).get("url") or [None])[0]
            if q and str(q).startswith("https://"):
                return str(q).strip()
    except Exception:
        pass
    return href


class _BriefHtmlParser(HTMLParser):
    SKIP_TAGS = {"script", "style", "noscript", "svg", "head"}
    BLOCK_TAGS = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"}

    def __init__(self, base_url):
        super().__init__()
        self.base_url = base_url
        self.skip_depth = 0
        self.in_title = False
        self.title_parts = []
        self.parts = []
        self.links = []
        self._seen_links = set()

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self.skip_depth += 1
        if t == "title":
            self.in_title = True
        if t in self.BLOCK_TAGS and self.skip_depth == 0:
            self.parts.append("\n")
        if t == "a":
            href = dict(attrs).get("href") or ""
            href = _unwrap_google_redirect(urljoin(self.base_url, href.strip()))
            if href.lower().startswith("https://") and href not in self._seen_links:
                # Ignore noisy Google Docs internal/font links
                host = (urlsplit(href).hostname or "").lower()
                if not any(bad in host for bad in ("fonts.googleapis.com", "gstatic.com", "accounts.google.com")):
                    self._seen_links.add(href)
                    self.links.append(href)

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in self.SKIP_TAGS and self.skip_depth > 0:
            self.skip_depth -= 1
        if t == "title":
            self.in_title = False
        if t in self.BLOCK_TAGS and self.skip_depth == 0:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        elif self.skip_depth == 0:
            self.parts.append(data)

    def result(self):
        raw = "".join(self.parts)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        clean = "\n".join(ln for ln in lines if ln)
        title = re.sub(r"\s+", " ", "".join(self.title_parts)).strip()
        return title, clean, self.links


def _assert_public_https_url(raw_url):
    text = str(raw_url or "").strip()
    m = re.search(r"https?://[^\s)\]\"'<>]+", text, re.IGNORECASE)
    if m:
        url = m.group(0).rstrip(".,;:!?")
        if url.lower().startswith("http://"):
            url = "https://" + url[7:]
    else:
        m_bare = re.search(
            r"(?:(?:www\.)?(?:docs\.google\.com|drive\.google\.com|notion\.site|notion\.so|whop\.com|dropbox\.com)/[^\s)\]\"'<>]+)",
            text,
            re.IGNORECASE,
        )
        if not m_bare:
            raise ValueError("Enter a public HTTPS link (Google Doc, Google Drive, Notion, PDF, or webpage).")
        url = "https://" + m_bare.group(0).rstrip(".,;:!?")

    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if p.scheme != "https" or not host or p.username or p.password:
        raise ValueError("Enter a valid public HTTPS brief URL.")
    if host in ("localhost", "127.0.0.1", "0.0.0.0") or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("Private or local network URLs cannot be imported.")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global:
                raise ValueError("Private or internal IP addresses cannot be imported.")
    except ValueError:
        raise
    except OSError:
        raise ValueError(f"Could not resolve host '{host}'. Check the link and try again.") from None
    return url, p


def fetch_brief_url(raw_url):
    """Fetch rules text and embedded resource links from a public Google Doc, Drive folder/file, Notion, PDF, or webpage."""
    url, p = _assert_public_https_url(raw_url)
    host = (p.hostname or "").lower()
    path = p.path or ""

    # 1. Google Docs — grab clean plain text AND hidden clickable links from HTML export
    m_gdoc = re.search(r"/document/d/([A-Za-z0-9_-]{15,})", path) if "docs.google.com" in host else None
    if m_gdoc:
        doc_id = m_gdoc.group(1)
        canonical = f"https://docs.google.com/document/d/{doc_id}/edit"
        txt_r = requests.get(
            f"https://docs.google.com/document/d/{doc_id}/export?format=txt",
            headers={"User-Agent": BRIEF_UA},
            timeout=(8, 20),
        )
        if txt_r.status_code in (401, 403) or "accounts.google.com" in (txt_r.url or ""):
            raise ValueError(
                "This Google Doc is private. Open it on your phone, copy the text, and paste it in the Rules box below."
            )
        if not txt_r.ok:
            raise ValueError(f"Could not read Google Doc (HTTP {txt_r.status_code}). Paste the rules text manually below.")
        text = txt_r.content.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n").strip()
        links = []
        title = ""
        try:
            html_r = requests.get(
                f"https://docs.google.com/document/d/{doc_id}/export?format=html",
                headers={"User-Agent": BRIEF_UA},
                timeout=(8, 20),
            )
            if html_r.ok and "accounts.google.com" not in (html_r.url or ""):
                parser = _BriefHtmlParser(canonical)
                parser.feed(html_r.text)
                h_title, _, h_links = parser.result()
                if h_title:
                    title = h_title
                links = h_links
        except Exception:
            pass
        if not text:
            raise ValueError("Google Doc appears empty or requires sign-in. Paste the rules text below.")
        if not title:
            first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
            title = first_line[:80] if 3 <= len(first_line) <= 100 else "Google Doc Brief"
        missing = [u for u in links if u not in text]
        if missing:
            text = text + "\n\nLINKED RESOURCES:\n" + "\n".join(missing[:40])
        return {"url": canonical, "title": title, "text": text[:190000], "links": links[:40]}

    # 2. Google Sheets — CSV export
    m_gsheet = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{15,})", path) if "docs.google.com" in host else None
    if m_gsheet:
        sheet_id = m_gsheet.group(1)
        canonical = f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"
        r = requests.get(
            f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv",
            headers={"User-Agent": BRIEF_UA},
            timeout=(8, 20),
        )
        if r.status_code in (401, 403) or "accounts.google.com" in (r.url or ""):
            raise ValueError("This Google Sheet is private. Copy and paste the rules text below.")
        if not r.ok:
            raise ValueError(f"Could not read Google Sheet (HTTP {r.status_code}).")
        text = r.content.decode("utf-8-sig", errors="replace").strip()
        links = list(dict.fromkeys(u.rstrip(".,;:!)") for u in RESOURCE_URL_RE.findall(text)))
        return {"url": canonical, "title": "Google Sheet Brief", "text": text[:190000], "links": links[:40]}

    # 3. Google Drive Folder — crawl public video files inside
    m_folder = re.search(r"/drive/folders/([A-Za-z0-9_-]{15,})", path) if "drive.google.com" in host else None
    if m_folder:
        folder_id = m_folder.group(1)
        canonical = f"https://drive.google.com/drive/folders/{folder_id}"
        from campaign_sources import _gdrive_folder_entries
        entries = _gdrive_folder_entries(folder_id)
        lines = [f"GOOGLE DRIVE SOURCE FOLDER: {canonical}"]
        links = [canonical]
        for ent in entries[:30]:
            lines.append(f"- {ent['title']}: {ent['url']}")
            links.append(ent["url"])
        if not entries:
            lines.append("(Folder linked — open in Drive or check Files tab if it contains non-video assets.)")
        return {
            "url": canonical,
            "title": f"Drive Folder ({len(entries)} video{'s' if len(entries) != 1 else ''})",
            "text": "\n".join(lines),
            "links": links,
        }

    # 4. Google Drive single file (PDF/TXT brief or video)
    if "drive.google.com" in host:
        m_file = re.search(r"/file/d/([A-Za-z0-9_-]{15,})", path)
        fid = m_file.group(1) if m_file else (parse_qs(p.query).get("id") or [None])[0]
        if fid and re.fullmatch(r"[A-Za-z0-9_-]{15,}", fid):
            canonical = f"https://drive.google.com/file/d/{fid}/view"
            dl = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
            r = requests.get(dl, headers={"User-Agent": BRIEF_UA}, timeout=(8, 25), stream=True)
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "pdf" in ctype or "text/plain" in ctype or "markdown" in ctype:
                raw = b""
                for chunk in r.iter_content(65536):
                    raw += chunk
                    if len(raw) > 15 * 1024**2:
                        break
                ext = ".pdf" if "pdf" in ctype else ".txt"
                text = extract("brief" + ext, raw)
                links = list(dict.fromkeys(u.rstrip(".,;:!)") for u in RESOURCE_URL_RE.findall(text)))
                return {"url": canonical, "title": "Google Drive Brief", "text": text, "links": links[:40]}
            r.close()
            return {
                "url": canonical,
                "title": "Google Drive Source File",
                "text": f"GOOGLE DRIVE SOURCE FILE: {canonical}",
                "links": [canonical],
            }

    # 5. Generic public HTTPS brief page, PDF, or TXT/MD URL
    resp = requests.get(url, headers={"User-Agent": BRIEF_UA}, timeout=(8, 25), allow_redirects=True, stream=True)
    if resp.status_code in (401, 403):
        raise ValueError("This link requires sign-in (private page). Copy the rules text and paste it in the box below.")
    if not resp.ok:
        raise ValueError(f"Could not open link (HTTP {resp.status_code}). Paste the rules text manually below.")

    ctype = (resp.headers.get("Content-Type") or "").lower()
    raw = b""
    for chunk in resp.iter_content(65536):
        raw += chunk
        if len(raw) > 12 * 1024**2:
            break

    if "application/pdf" in ctype or path.lower().endswith(".pdf"):
        text = extract("brief.pdf", raw)
        links = list(dict.fromkeys(u.rstrip(".,;:!)") for u in RESOURCE_URL_RE.findall(text)))
        return {"url": url, "title": Path(path).name or "PDF Brief", "text": text, "links": links[:40]}

    if "text/plain" in ctype or "text/markdown" in ctype or path.lower().endswith((".txt", ".md")):
        text = extract("brief.txt", raw)
        links = list(dict.fromkeys(u.rstrip(".,;:!)") for u in RESOURCE_URL_RE.findall(text)))
        return {"url": url, "title": Path(path).name or "Text Brief", "text": text, "links": links[:40]}

    html_text = raw.decode(resp.encoding or "utf-8", errors="replace")
    parser = _BriefHtmlParser(resp.url or url)
    parser.feed(html_text)
    title, text, links = parser.result()
    if len(text) < 40 and not links:
        raise ValueError(
            "This page didn't expose readable public text (it may require login or JavaScript, like private Notion/Discord). Copy the text and paste it below."
        )
    missing = [u for u in links if u not in text]
    if missing:
        text = (text + "\n\nLINKED RESOURCES:\n" + "\n".join(missing[:40])).strip()
    return {"url": url, "title": title or host, "text": text[:190000], "links": links[:40]}
