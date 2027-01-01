"""Google Drive persistent storage and automatic boot restore for CutVelo Cloud.

Survives Render free-tier ephemeral disk wipes by backing up:
- Library clip MP4 files (4 MB resumable chunks, low RAM)
- Clip metadata + settings snapshot (relay-cloud-state.json)
- Encrypted OAuth credentials (direct-credentials.enc, already Fernet-encrypted)

Also auto-imports any standalone .mp4 files placed directly in the configured
Google Drive folder (matching captions from CAPTIONS_AND_POST_PACK.md when present)
and downloads video bytes lazily on demand when streamed/vaulted/published.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_API = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"

STATE_FILENAME = "relay-cloud-state.json"
VAULT_FILENAME = "relay-cloud-vault.enc"
CAPTIONS_PACK_FILENAME = "CAPTIONS_AND_POST_PACK.md"

KNOWN_CAMPAIGNS = (
    ("xshot", "bd77fe6f-c132-42c8-bbf3-a6a1cda7e202", "[VIRAL] XSHOT V2 Clipping"),
    ("freecash", "cd7530ed-5e39-4d58-b418-75a8206ba4ae", "Freecash Christmas Road Trip"),
    ("foltyn", "ec9a0d02-4ff0-4d0d-a85f-9b5bcf699388", "GTA 6 x Foltyn"),
)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _parse_service_account(raw: str) -> dict | None:
    text = (raw or "").strip()
    if not text:
        return None
    if not text.startswith("{"):
        try:
            text = base64.b64decode(text).decode("utf-8")
        except Exception:
            return None
    try:
        parsed = json.loads(text)
    except Exception:
        return None
    if isinstance(parsed, dict) and parsed.get("client_email") and parsed.get("private_key"):
        return parsed
    return None


def parse_captions_pack(md_text: str) -> dict[str, dict]:
    """Parse CAPTIONS_AND_POST_PACK.md into filename -> metadata mapping."""
    result: dict[str, dict] = {}
    if not md_text:
        return result
    blocks = re.split(r"(?m)^##\s+\d+\.\s+`([^`]+)`\s*$", md_text)
    for i in range(1, len(blocks) - 1, 2):
        fname = blocks[i].strip()
        body = blocks[i + 1]
        entry: dict[str, str] = {}
        for label, key in (
            ("YouTube Title", "youtube_title"),
            ("YouTube Desc", "description"),
            ("Instagram", "instagram_title"),
            ("TikTok", "tiktok_title"),
        ):
            m = re.search(rf"(?m)^-\s+\*\*{re.escape(label)}:\*\*\s*(.+)$", body)
            if m:
                entry[key] = m.group(1).strip()
        if entry:
            result[fname] = entry
    return result


class DriveSync:
    """Lightweight Google Drive v3 persistence manager for CutVelo Cloud."""

    def __init__(self, store, vault, data_dir: Path, logger=None):
        self.store = store
        self.vault = vault
        self.data = Path(data_dir)
        self.logger = logger
        self._token_lock = threading.Lock()
        self._access_token = ""
        self._token_expires = 0.0
        self._sync_lock = threading.Lock()
        self._clip_locks: dict[str, threading.Lock] = {}
        self._clip_locks_guard = threading.Lock()
        self._state_dirty = threading.Event()
        self._video_queue: list[str] = []
        self._video_queue_lock = threading.Lock()
        self._deleted_lock = threading.Lock()
        self._deleted_drive_ids: set[str] = set()
        self._deleted_filenames: set[str] = set()
        self.max_local_cache_bytes = max(
            100, int(os.environ.get("RELAY_LOCAL_VIDEO_CACHE_MB", "350") or "350")
        ) * 1024 * 1024
        self.last_sync_at = ""
        self.last_error = ""
        self.restoring = False
        self._boot_restore_done = False
        self._explicit_disconnect = False
        self._worker_started = False
        self.campaign_alerts = None

    def _log(self, msg: str):
        if self.logger:
            try:
                self.logger.info("[drive_sync] %s", msg)
            except Exception:
                pass

    def _clip_lock(self, clip_id: str) -> threading.Lock:
        with self._clip_locks_guard:
            return self._clip_locks.setdefault(clip_id, threading.Lock())

    def _raw_config(self) -> dict:
        saved = {}
        try:
            saved = self.vault.get("google_drive", {}) or {}
        except Exception:
            saved = {}
        folder_id = (
            os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "").strip()
            or str(saved.get("folder_id", "")).strip()
        )
        sa_raw = (
            os.environ.get("GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON", "").strip()
            or str(saved.get("service_account_json", "")).strip()
        )
        refresh_token = (
            os.environ.get("GOOGLE_DRIVE_REFRESH_TOKEN", "").strip()
            or str(saved.get("refresh_token", "")).strip()
        )
        client_id = (
            os.environ.get("GOOGLE_DRIVE_CLIENT_ID", "").strip()
            or os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
            or str(saved.get("client_id", "")).strip()
        )
        client_secret = (
            os.environ.get("GOOGLE_DRIVE_CLIENT_SECRET", "").strip()
            or os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
            or str(saved.get("client_secret", "")).strip()
        )
        sa = _parse_service_account(sa_raw)
        auth_mode = ""
        if sa:
            auth_mode = "service_account"
        elif refresh_token and client_id and client_secret:
            auth_mode = "oauth_refresh"
        return {
            "folder_id": folder_id,
            "service_account": sa,
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_mode": auth_mode,
        }

    def configured(self) -> bool:
        cfg = self._raw_config()
        return bool(cfg["folder_id"] and cfg["auth_mode"])

    def status(self) -> dict:
        cfg = self._raw_config()
        clips = self.store.clips()
        backed = sum(1 for c in clips if c.get("drive_file_id"))
        return {
            "configured": bool(cfg["folder_id"] and cfg["auth_mode"]),
            "auth_mode": cfg["auth_mode"] or "none",
            "folder_id": cfg["folder_id"],
            "service_account_email": (cfg["service_account"] or {}).get("client_email", ""),
            "last_sync_at": self.last_sync_at,
            "last_error": self.last_error,
            "restoring": self.restoring,
            "backed_up_clips": backed,
            "total_clips": len(clips),
        }

    def save_config(self, payload: dict) -> dict:
        current = self.vault.get("google_drive", {}) or {}
        if "folder_id" in payload:
            raw_fid = str(payload.get("folder_id") or "").strip()
            m = re.search(r"/folders/([A-Za-z0-9_-]+)", raw_fid)
            current["folder_id"] = m.group(1) if m else raw_fid
        if payload.get("clear_credentials"):
            current.pop("service_account_json", None)
            current.pop("refresh_token", None)
            current.pop("client_id", None)
            current.pop("client_secret", None)
        else:
            if "service_account_json" in payload and str(payload["service_account_json"]).strip():
                raw_sa = str(payload["service_account_json"]).strip()
                if not _parse_service_account(raw_sa):
                    raise ValueError("Invalid Google Service Account JSON (missing client_email or private_key).")
                current["service_account_json"] = raw_sa
            for k in ("refresh_token", "client_id", "client_secret"):
                if k in payload and str(payload[k]).strip():
                    current[k] = str(payload[k]).strip()
        self.vault.set("google_drive", current)
        with self._token_lock:
            self._access_token = ""
            self._token_expires = 0.0
        if self.configured():
            # Verify token & folder readability right away
            self._get_token(force=True)
            self._list_folder_files()
            self.start_worker()
            self.trigger_sync_async()
        return self.status()

    def _get_token(self, force: bool = False) -> str:
        with self._token_lock:
            now = time.time()
            if not force and self._access_token and now < self._token_expires - 90:
                return self._access_token
            cfg = self._raw_config()
            if cfg["auth_mode"] == "service_account":
                sa = cfg["service_account"]
                header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
                claims = _b64url(
                    json.dumps(
                        {
                            "iss": sa["client_email"],
                            "scope": DRIVE_SCOPE,
                            "aud": TOKEN_URL,
                            "iat": int(now),
                            "exp": int(now) + 3600,
                        }
                    ).encode()
                )
                signing_input = f"{header}.{claims}".encode("ascii")
                private_key = serialization.load_pem_private_key(
                    sa["private_key"].encode("utf-8"), password=None
                )
                sig = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
                assertion = f"{header}.{claims}.{_b64url(sig)}"
                resp = requests.post(
                    TOKEN_URL,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                        "assertion": assertion,
                    },
                    timeout=20,
                )
            elif cfg["auth_mode"] == "oauth_refresh":
                resp = requests.post(
                    TOKEN_URL,
                    data={
                        "client_id": cfg["client_id"],
                        "client_secret": cfg["client_secret"],
                        "refresh_token": cfg["refresh_token"],
                        "grant_type": "refresh_token",
                    },
                    timeout=20,
                )
            else:
                raise RuntimeError("Google Drive credentials are not configured.")
            if resp.status_code >= 400:
                raise RuntimeError(f"Google OAuth error ({resp.status_code}): {resp.text[:200]}")
            data = resp.json()
            self._access_token = data["access_token"]
            self._token_expires = now + float(data.get("expires_in", 3600))
            return self._access_token

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._get_token()}"}

    def _list_folder_files(self, folder_id: str | None = None) -> list[dict]:
        cfg = self._raw_config()
        target_id = folder_id or cfg["folder_id"]
        files: list[dict] = []
        page_token = ""
        while True:
            params = {
                "q": f"'{target_id}' in parents and trashed = false",
                "fields": "nextPageToken, files(id, name, size, mimeType, modifiedTime, thumbnailLink)",
                "pageSize": 200,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            r = requests.get(f"{DRIVE_API}/files", headers=self._auth_headers(), params=params, timeout=30)
            if r.status_code >= 400:
                raise RuntimeError(f"Drive list failed ({r.status_code}): {r.text[:200]}")
            body = r.json()
            files.extend(body.get("files") or [])
            page_token = body.get("nextPageToken") or ""
            if not page_token:
                break
        return files

    def _download_bytes(self, file_id: str) -> bytes:
        r = requests.get(
            f"{DRIVE_API}/files/{file_id}",
            headers=self._auth_headers(),
            params={"alt": "media", "supportsAllDrives": "true"},
            timeout=60,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"Drive download failed ({r.status_code}): {r.text[:200]}")
        return r.content

    def _download_to_file(self, file_id: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        with requests.get(
            f"{DRIVE_API}/files/{file_id}",
            headers=self._auth_headers(),
            params={"alt": "media", "supportsAllDrives": "true"},
            stream=True,
            timeout=180,
        ) as r:
            if r.status_code >= 400:
                raise RuntimeError(f"Drive stream download failed ({r.status_code}): {r.text[:200]}")
            with tmp.open("wb") as fh:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        fh.write(chunk)
        os.replace(tmp, dest)
        return dest

    def _upload_small(self, name: str, data: bytes, mime: str, existing_id: str | None = None) -> str:
        folder_id = self._raw_config()["folder_id"]
        if existing_id:
            r = requests.patch(
                f"{DRIVE_UPLOAD_API}/files/{existing_id}",
                headers={**self._auth_headers(), "Content-Type": mime},
                params={"uploadType": "media", "supportsAllDrives": "true"},
                data=data,
                timeout=60,
            )
            if r.status_code >= 400:
                raise RuntimeError(f"Drive update failed ({r.status_code}): {r.text[:200]}")
            return r.json()["id"]
        meta = json.dumps({"name": name, "parents": [folder_id]}).encode("utf-8")
        boundary = "----RelayDriveBoundary" + hashlib.md5(name.encode()).hexdigest()[:12]
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
            + meta
            + f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode()
            + data
            + f"\r\n--{boundary}--\r\n".encode()
        )
        r = requests.post(
            f"{DRIVE_UPLOAD_API}/files",
            headers={
                **self._auth_headers(),
                "Content-Type": f"multipart/related; boundary={boundary}",
            },
            params={"uploadType": "multipart", "supportsAllDrives": "true"},
            data=body,
            timeout=60,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"Drive upload failed ({r.status_code}): {r.text[:200]}")
        return r.json()["id"]

    def _upload_resumable_file(self, name: str, path: Path, mime: str = "video/mp4", existing_id: str | None = None) -> str:
        folder_id = self._raw_config()["folder_id"]
        total = path.stat().st_size
        if existing_id:
            init_url = f"{DRIVE_UPLOAD_API}/files/{existing_id}"
            init_method = requests.patch
            meta = {"name": name}
        else:
            init_url = f"{DRIVE_UPLOAD_API}/files"
            init_method = requests.post
            meta = {"name": name, "parents": [folder_id]}
        init_resp = init_method(
            init_url,
            headers={
                **self._auth_headers(),
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": mime,
                "X-Upload-Content-Length": str(total),
            },
            params={"uploadType": "resumable", "supportsAllDrives": "true"},
            data=json.dumps(meta),
            timeout=30,
        )
        if init_resp.status_code >= 400 or "Location" not in init_resp.headers:
            raise RuntimeError(f"Drive resumable init failed ({init_resp.status_code}): {init_resp.text[:200]}")
        session_uri = init_resp.headers["Location"]
        chunk_size = 4 * 1024 * 1024  # 4 MB chunks -> tiny RAM footprint
        offset = 0
        with path.open("rb") as fh:
            while offset < total:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                end = offset + len(chunk) - 1
                resp = requests.put(
                    session_uri,
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{total}",
                        "Content-Type": mime,
                    },
                    data=chunk,
                    timeout=120,
                )
                if resp.status_code in (200, 201):
                    return resp.json()["id"]
                if resp.status_code != 308:
                    raise RuntimeError(f"Drive chunk upload failed ({resp.status_code}): {resp.text[:200]}")
                offset += len(chunk)
        raise RuntimeError("Drive resumable upload finished without returning a file ID.")

    def start_worker(self):
        if self._worker_started:
            return
        self._worker_started = True
        t = threading.Thread(target=self._worker_loop, daemon=True, name="drive-sync-worker")
        t.start()

    def _worker_loop(self):
        while True:
            time.sleep(2.0)
            if not self.configured():
                continue
            # Process any queued clip video backups first
            clip_id = None
            with self._video_queue_lock:
                if self._video_queue:
                    clip_id = self._video_queue.pop(0)
            if clip_id:
                try:
                    self.backup_clip_video(clip_id)
                except Exception as exc:
                    self.last_error = f"Clip backup failed: {exc}"
                    self._log(self.last_error)
            if self._state_dirty.is_set():
                self._state_dirty.clear()
                try:
                    self.backup_state_now()
                except Exception as exc:
                    self.last_error = f"State backup failed: {exc}"
                    self._log(self.last_error)

    def mark_state_dirty(self):
        if self.configured():
            self.start_worker()
            self._state_dirty.set()

    def enqueue_clip_backup(self, clip_id: str):
        if not self.configured():
            return
        # Service accounts have 0 personal Drive storage quota for binary MP4s; skip to save Render bandwidth.
        cfg = self._config()
        if cfg.get("auth_mode") == "service_account":
            return
        self.start_worker()
        with self._video_queue_lock:
            if clip_id not in self._video_queue:
                self._video_queue.append(clip_id)

    def backup_clip_video(self, clip_id: str) -> str | None:
        if not self.configured():
            return None
        with self._clip_lock(clip_id):
            clip = self.store.get(clip_id)
            if not clip:
                return None
            vpath = Path(clip.get("video") or "")
            if not vpath.is_file():
                return clip.get("drive_file_id")
            fname = str(clip.get("filename") or f"{clip_id}.mp4").strip()
            if not fname.lower().endswith(".mp4"):
                fname += ".mp4"
            local_size = vpath.stat().st_size
            files = self._list_folder_files()
            existing = next((f for f in files if f.get("name") == fname), None)
            if existing and int(existing.get("size") or 0) == local_size:
                fid = existing["id"]
            else:
                fid = self._upload_resumable_file(
                    fname, vpath, mime="video/mp4", existing_id=existing["id"] if existing else None
                )
            clip["drive_file_id"] = fid
            clip["drive_backed_up_at"] = datetime.now(timezone.utc).isoformat()
            self.store.save(clip)
            self._state_dirty.set()
            self.last_sync_at = datetime.now(timezone.utc).isoformat()
            self.last_error = ""
            return fid

    def mark_deleted(self, clip_or_clips):
        """Record deleted clips so Drive auto-import never resurrects them after restarts."""
        items = clip_or_clips if isinstance(clip_or_clips, (list, tuple, set)) else [clip_or_clips]
        changed = False
        with self._deleted_lock:
            for clip in items:
                if not isinstance(clip, dict):
                    continue
                fid = str(clip.get("drive_file_id") or "").strip()
                fname = str(clip.get("filename") or "").strip()
                if fid and fid not in self._deleted_drive_ids:
                    self._deleted_drive_ids.add(fid)
                    changed = True
                if fname and fname not in self._deleted_filenames:
                    self._deleted_filenames.add(fname)
                    changed = True
        if changed or items:
            self.mark_state_dirty()

    def unmark_deleted(self, drive_file_id: str = "", filename: str = ""):
        with self._deleted_lock:
            if drive_file_id:
                self._deleted_drive_ids.discard(str(drive_file_id).strip())
            if filename:
                self._deleted_filenames.discard(str(filename).strip())

    def mark_explicit_disconnect(self):
        self._explicit_disconnect = True

    def _export_auth_tables(self) -> tuple[list[dict], list[dict], list[dict]]:
        users_rows: list[dict] = []
        sess_rows: list[dict] = []
        claims_rows: list[dict] = []
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            with self.store.connect() as db:
                for r in db.execute(
                    "SELECT id, handle, handle_lower, email, password_hash, provider, provider_sub, display_name, created_at, last_login_at FROM users"
                ).fetchall():
                    users_rows.append(dict(r))
                for r in db.execute(
                    "SELECT token, user_id, created_at, expires_at FROM user_sessions WHERE expires_at > ?",
                    (now_iso,),
                ).fetchall():
                    sess_rows.append(dict(r))
                for r in db.execute(
                    "SELECT platform, account_id, user_id, user_handle, account_name, claimed_at FROM social_account_claims"
                ).fetchall():
                    claims_rows.append(dict(r))
        except Exception:
            pass
        return users_rows, sess_rows, claims_rows

    def _restore_auth_tables(self, users_rows: list, sess_rows: list, claims_rows: list | None = None):
        if not users_rows and not sess_rows and not claims_rows:
            return
        try:
            with self.store.connect() as db:
                for u in users_rows or []:
                    if not isinstance(u, dict) or not u.get("id"):
                        continue
                    db.execute(
                        """
                        INSERT OR IGNORE INTO users
                        (id, handle, handle_lower, email, password_hash, provider, provider_sub, display_name, created_at, last_login_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            u.get("id", ""),
                            u.get("handle", ""),
                            u.get("handle_lower", ""),
                            u.get("email", ""),
                            u.get("password_hash", ""),
                            u.get("provider", "email"),
                            u.get("provider_sub", ""),
                            u.get("display_name", ""),
                            u.get("created_at", ""),
                            u.get("last_login_at", ""),
                        ),
                    )
                for s in sess_rows or []:
                    if not isinstance(s, dict) or not s.get("token"):
                        continue
                    db.execute(
                        """
                        INSERT OR IGNORE INTO user_sessions (token, user_id, created_at, expires_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (
                            s.get("token", ""),
                            s.get("user_id", ""),
                            s.get("created_at", ""),
                            s.get("expires_at", ""),
                        ),
                    )
                for c in claims_rows or []:
                    if not isinstance(c, dict) or not c.get("platform") or not c.get("account_id"):
                        continue
                    db.execute(
                        """
                        INSERT OR IGNORE INTO social_account_claims
                        (platform, account_id, user_id, user_handle, account_name, claimed_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            c.get("platform", ""),
                            c.get("account_id", ""),
                            c.get("user_id", ""),
                            c.get("user_handle", ""),
                            c.get("account_name", ""),
                            c.get("claimed_at", ""),
                        ),
                    )
        except Exception as exc:
            self._log(f"Auth tables restore skipped: {exc}")

    def _export_leaderboard(self) -> list[dict]:
        rows_out: list[dict] = []
        try:
            with self.store.connect() as db:
                for r in db.execute(
                    "SELECT user_key, display_handle, display_handle_lower, opted_in, total_views, total_likes, total_comments, total_posts, youtube_views, instagram_views, tiktok_views, updated_at FROM leaderboard_entries"
                ).fetchall():
                    rows_out.append(dict(r))
        except Exception:
            pass
        return rows_out

    def _restore_leaderboard(self, entries: list | None):
        if not entries:
            return
        try:
            with self.store.connect() as db:
                for e in entries:
                    if not isinstance(e, dict) or not e.get("user_key"):
                        continue
                    db.execute(
                        """
                        INSERT OR IGNORE INTO leaderboard_entries
                        (user_key, display_handle, display_handle_lower, opted_in, total_views, total_likes, total_comments, total_posts, youtube_views, instagram_views, tiktok_views, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            e.get("user_key", ""),
                            e.get("display_handle", ""),
                            e.get("display_handle_lower", ""),
                            int(e.get("opted_in") or 0),
                            int(e.get("total_views") or 0),
                            int(e.get("total_likes") or 0),
                            int(e.get("total_comments") or 0),
                            int(e.get("total_posts") or 0),
                            int(e.get("youtube_views") or 0),
                            int(e.get("instagram_views") or 0),
                            int(e.get("tiktok_views") or 0),
                            e.get("updated_at", ""),
                        ),
                    )
        except Exception as exc:
            self._log(f"Leaderboard restore skipped: {exc}")

    def _export_user_plans(self) -> list[dict]:
        rows_out: list[dict] = []
        try:
            with self.store.connect() as db:
                for r in db.execute(
                    "SELECT user_id, plan_id, source, updated_at FROM user_plans"
                ).fetchall():
                    rows_out.append(dict(r))
        except Exception:
            pass
        return rows_out

    def _restore_user_plans(self, rows_in: list | None):
        if not rows_in:
            return
        try:
            with self.store.connect() as db:
                for p in rows_in:
                    if not isinstance(p, dict) or not p.get("user_id"):
                        continue
                    db.execute(
                        "INSERT OR IGNORE INTO user_plans (user_id, plan_id, source, updated_at) VALUES (?, ?, ?, ?)",
                        (p.get("user_id", ""), p.get("plan_id", "free"), p.get("source", "app"), p.get("updated_at", "")),
                    )
        except Exception as exc:
            self._log(f"User plans restore skipped: {exc}")

    def backup_state_now(self, force: bool = False):
        if not self.configured():
            return
        if not force and not getattr(self, "_boot_restore_done", False):
            # Never overwrite Drive backups before the initial cold-boot restore has finished
            return
        with self._sync_lock:
            files = self._list_folder_files()
            by_name = {f["name"]: f for f in files}
            with self._deleted_lock:
                deleted_ids = sorted(self._deleted_drive_ids)
                deleted_names = sorted(self._deleted_filenames)
            auth_users, auth_sessions, auth_claims = self._export_auth_tables()
            leaderboard_rows = self._export_leaderboard()
            user_plans = self._export_user_plans()
            snapshot = {
                "version": 1,
                "saved_at": datetime.now(timezone.utc).isoformat(),
                "settings": self.store.settings(),
                "clips": self.store.clips(),
                "deleted_drive_ids": deleted_ids,
                "deleted_filenames": deleted_names,
                "auth_users": auth_users,
                "auth_sessions": auth_sessions,
                "auth_claims": auth_claims,
                "leaderboard_entries": leaderboard_rows,
                "user_plans": user_plans,
            }
            if self.campaign_alerts is not None:
                try:
                    snapshot["campaign_alerts"] = self.campaign_alerts.export_snapshot()
                except Exception as exc:
                    self._log(f"Campaign alerts snapshot skipped: {exc}")
            payload = json.dumps(snapshot, indent=2, ensure_ascii=False).encode("utf-8")
            self._upload_small(
                STATE_FILENAME,
                payload,
                "application/json",
                existing_id=by_name[STATE_FILENAME]["id"] if STATE_FILENAME in by_name else None,
            )
            if self.vault.path.is_file():
                # Anti-clobber guard: never overwrite a Drive vault that has connected YouTube/Instagram
                # accounts with an empty local vault unless the user explicitly disconnected.
                local_has_social = bool(
                    self.vault.get("youtube")
                    or self.vault.get("instagram")
                    or self.vault.get("youtube_accounts")
                    or self.vault.get("instagram_accounts")
                )
                skip_vault_upload = False
                if not local_has_social and not self._explicit_disconnect and VAULT_FILENAME in by_name:
                    try:
                        enc = self._download_bytes(by_name[VAULT_FILENAME]["id"])
                        remote_vals = json.loads(self.vault.crypt(enc, True)) if enc else {}
                        if isinstance(remote_vals, dict) and (
                            remote_vals.get("youtube")
                            or remote_vals.get("instagram")
                            or remote_vals.get("youtube_accounts")
                            or remote_vals.get("instagram_accounts")
                        ):
                            self._log("Protected Drive vault from empty-local overwrite; keeping saved accounts.")
                            skip_vault_upload = True
                    except Exception:
                        pass
                if not skip_vault_upload:
                    self._upload_small(
                        VAULT_FILENAME,
                        self.vault.path.read_bytes(),
                        "application/octet-stream",
                        existing_id=by_name[VAULT_FILENAME]["id"] if VAULT_FILENAME in by_name else None,
                    )
                    if local_has_social:
                        self._explicit_disconnect = False
            self.last_sync_at = datetime.now(timezone.utc).isoformat()
            self.last_error = ""

    def _infer_campaign_for_filename(self, fname: str) -> dict | None:
        low = fname.lower()
        for prefix, cid, title in KNOWN_CAMPAIGNS:
            if prefix in low:
                return {"id": cid, "title": title}
        return None

    def restore_and_sync_now(self) -> dict:
        """Restore vault/state/clips from Drive (after Render wipe) and import any new Drive MP4s."""
        if not self.configured():
            return {"ok": False, "error": "Google Drive is not configured."}
        self.restoring = True
        restored_clips = 0
        imported_clips = 0
        restored_vault = False
        try:
            with self._sync_lock:
                files = self._list_folder_files()
                by_name = {f["name"]: f for f in files}

                # 1. Restore & merge encrypted Vault from Drive (even if _mobile_token() already created a local file on boot)
                if VAULT_FILENAME in by_name:
                    try:
                        vfid = by_name[VAULT_FILENAME]["id"]
                        enc = self._download_bytes(vfid)
                        remote_vals = {}
                        if enc:
                            try:
                                raw = json.loads(self.vault.crypt(enc, True))
                                if isinstance(raw, dict):
                                    remote_vals = raw
                            except Exception:
                                remote_vals = {}

                        # If latest revision lost instagram/youtube due to an earlier cold-boot race, recover from previous Drive revision
                        if not remote_vals.get("instagram") and not remote_vals.get("youtube"):
                            try:
                                rev_r = requests.get(
                                    f"{DRIVE_API}/files/{vfid}/revisions",
                                    headers=self._auth_headers(),
                                    params={"fields": "revisions(id,modifiedTime)", "pageSize": 15},
                                    timeout=25,
                                )
                                if rev_r.ok:
                                    revs = list(reversed(rev_r.json().get("revisions") or []))
                                    for rev in revs[1:9]:
                                        rid = rev.get("id")
                                        if not rid:
                                            continue
                                        rr = requests.get(
                                            f"{DRIVE_API}/files/{vfid}/revisions/{rid}",
                                            headers=self._auth_headers(),
                                            params={"alt": "media"},
                                            timeout=30,
                                        )
                                        if not rr.ok or not rr.content:
                                            continue
                                        try:
                                            prev_vals = json.loads(self.vault.crypt(rr.content, True))
                                        except Exception:
                                            continue
                                        if isinstance(prev_vals, dict) and (prev_vals.get("instagram") or prev_vals.get("youtube")):
                                            for k, v in prev_vals.items():
                                                if k not in remote_vals or not remote_vals.get(k):
                                                    remote_vals[k] = v
                                            self._log(f"Recovered social credentials from Drive vault revision {rid}")
                                            break
                            except Exception as rev_exc:
                                self._log(f"Vault revision check skipped: {rev_exc}")

                        if remote_vals:
                            with self.vault.lock:
                                try:
                                    local_vals = self.vault._read()
                                except Exception:
                                    local_vals = {}
                                merged_vals = dict(local_vals)
                                changed_vault = False
                                for k, v in remote_vals.items():
                                    if v is None:
                                        continue
                                    # Restore any key missing locally, and always let Drive's saved pairing token / social accounts win on boot
                                    if k not in merged_vals or not merged_vals.get(k) or k in (
                                        "instagram",
                                        "instagram_accounts",
                                        "youtube",
                                        "youtube_accounts",
                                        "instagram_config",
                                        "youtube_config",
                                        "meta_pages",
                                        "mobile_pairing_token",
                                    ):
                                        if merged_vals.get(k) != v:
                                            merged_vals[k] = v
                                            changed_vault = True
                                if changed_vault or not self.vault.path.is_file():
                                    self.vault.path.parent.mkdir(parents=True, exist_ok=True)
                                    tmp = self.vault.path.with_suffix(".tmp")
                                    tmp.write_bytes(self.vault.crypt(json.dumps(merged_vals).encode()))
                                    if os.name != "nt":
                                        tmp.chmod(0o600)
                                    os.replace(tmp, self.vault.path)
                                    restored_vault = True
                    except Exception as exc:
                        self._log(f"Vault restore skipped: {exc}")

                # 2. Restore SQLite settings & clip records from relay-cloud-state.json if local library is empty
                local_clips = self.store.clips()
                local_by_id = {c["id"]: c for c in local_clips}
                local_by_name = {str(c.get("filename") or ""): c for c in local_clips}

                if STATE_FILENAME in by_name:
                    try:
                        snap = json.loads(self._download_bytes(by_name[STATE_FILENAME]["id"]).decode("utf-8"))
                        with self._deleted_lock:
                            for fid in snap.get("deleted_drive_ids") or []:
                                if str(fid).strip():
                                    self._deleted_drive_ids.add(str(fid).strip())
                            for fn in snap.get("deleted_filenames") or []:
                                if str(fn).strip():
                                    self._deleted_filenames.add(str(fn).strip())
                            deleted_ids_snapshot = set(self._deleted_drive_ids)
                            deleted_names_snapshot = set(self._deleted_filenames)
                        if not local_clips and isinstance(snap.get("settings"), dict):
                            self.store.save_settings(snap["settings"])
                        if self.campaign_alerts is not None and isinstance(snap.get("campaign_alerts"), dict):
                            try:
                                self.campaign_alerts.import_snapshot(snap["campaign_alerts"], overwrite=False)
                            except Exception as exc:
                                self._log(f"Campaign alerts restore skipped: {exc}")
                        if snap.get("auth_users") or snap.get("auth_sessions") or snap.get("auth_claims"):
                            self._restore_auth_tables(snap.get("auth_users"), snap.get("auth_sessions"), snap.get("auth_claims"))
                        if snap.get("leaderboard_entries"):
                            self._restore_leaderboard(snap.get("leaderboard_entries"))
                        if snap.get("user_plans"):
                            self._restore_user_plans(snap.get("user_plans"))
                        for clip in snap.get("clips") or []:
                            cid = clip.get("id")
                            if not cid or cid in local_by_id:
                                continue
                            if (
                                str(clip.get("drive_file_id") or "") in deleted_ids_snapshot
                                or str(clip.get("filename") or "") in deleted_names_snapshot
                            ):
                                continue
                            # Re-point local paths under current self.data directory
                            cdir = self.data / "clips" / cid
                            cdir.mkdir(parents=True, exist_ok=True)
                            clip["video"] = str(cdir / "video.mp4")
                            clip["cover"] = str(cdir / "cover.jpg")
                            if not clip.get("drive_file_id"):
                                match = by_name.get(str(clip.get("filename") or ""))
                                if match:
                                    clip["drive_file_id"] = match["id"]
                            if clip.get("drive_file_id"):
                                if clip.get("state") == "preparing":
                                    clip["state"] = "ready"
                                try:
                                    from content import sanitize_instagram_caption, INSTAGRAM_MAX_HASHTAGS
                                    meta = clip.get("metadata")
                                    if isinstance(meta, dict):
                                        if meta.get("instagram_title"):
                                            meta["instagram_title"] = sanitize_instagram_caption(meta["instagram_title"], INSTAGRAM_MAX_HASHTAGS)
                                        if isinstance(meta.get("instagram_hashtags"), list):
                                            meta["instagram_hashtags"] = meta["instagram_hashtags"][:INSTAGRAM_MAX_HASHTAGS]
                                except Exception:
                                    pass
                                try:
                                    self.store.add(clip)
                                    local_by_id[cid] = clip
                                    local_by_name[str(clip.get("filename") or "")] = clip
                                    restored_clips += 1
                                except Exception:
                                    pass
                    except Exception as exc:
                        self._log(f"State snapshot restore error: {exc}")

                with self._deleted_lock:
                    deleted_ids_snapshot = set(self._deleted_drive_ids)
                    deleted_names_snapshot = set(self._deleted_filenames)

                # 3. Auto-import any standalone .mp4 files in the Drive folder not yet in CutVelo Library
                captions_map: dict[str, dict] = {}
                if CAPTIONS_PACK_FILENAME in by_name:
                    try:
                        md_txt = self._download_bytes(by_name[CAPTIONS_PACK_FILENAME]["id"]).decode("utf-8", "replace")
                        captions_map = parse_captions_pack(md_txt)
                    except Exception:
                        captions_map = {}

                # Check optional 'covers' subfolder for pre-rendered crisp peak-action cover JPEGs
                cover_by_stem: dict[str, str] = {}
                covers_dir = by_name.get("covers")
                if covers_dir and covers_dir.get("mimeType") == "application/vnd.google-apps.folder":
                    try:
                        for cf in self._list_folder_files(covers_dir["id"]):
                            cname = str(cf.get("name") or "")
                            if cname.lower().endswith((".jpg", ".jpeg", ".png")):
                                cover_by_stem[Path(cname).stem] = cf["id"]
                    except Exception:
                        pass

                mp4_files = [
                    f for f in files
                    if str(f.get("name", "")).lower().endswith(".mp4")
                    and not str(f.get("name", "")).startswith(".")
                ]
                # Sort newest/alphabetical cleanly
                mp4_files.sort(key=lambda f: f.get("name", ""))
                saved_settings = self.store.settings()
                default_platforms = list(saved_settings.get("platforms") or ["instagram"])

                for f in mp4_files:
                    fname = f["name"]
                    fid = f["id"]
                    if fid in deleted_ids_snapshot or fname in deleted_names_snapshot:
                        continue
                    stem = Path(fname).stem
                    cover_fid = cover_by_stem.get(stem, "")
                    if fname in local_by_name:
                        # Ensure drive_file_id and custom cover_fid are linked
                        c = local_by_name[fname]
                        changed = False
                        if not c.get("drive_file_id"):
                            c["drive_file_id"] = fid
                            changed = True
                        if cover_fid and not c.get("custom_cover") and c.get("drive_cover_file_id") != cover_fid:
                            c["drive_cover_file_id"] = cover_fid
                            # Drop stale local auto-thumbnail so the upgraded peak-action cover is fetched
                            try:
                                Path(c.get("cover") or "").unlink(missing_ok=True)
                            except OSError:
                                pass
                            changed = True
                        if changed:
                            self.store.save(c)
                        continue
                    cid = hashlib.sha256(f"gdrive:{fid}".encode()).hexdigest()[:32]
                    if cid in local_by_id:
                        continue
                    cdir = self.data / "clips" / cid
                    cdir.mkdir(parents=True, exist_ok=True)
                    cap = captions_map.get(fname, {})
                    stem_title = stem.replace("_", " ").strip()
                    from content import sanitize_instagram_caption, INSTAGRAM_MAX_HASHTAGS
                    yt_title = cap.get("youtube_title") or stem_title
                    yt_desc = cap.get("description") or yt_title
                    ig_cap = sanitize_instagram_caption(cap.get("instagram_title") or yt_desc, INSTAGRAM_MAX_HASHTAGS)
                    tt_cap = cap.get("tiktok_title") or yt_desc
                    camp = self._infer_campaign_for_filename(fname)
                    clip = {
                        "id": cid,
                        "hash": hashlib.sha256(f"gdrive-file:{fid}:{f.get('size','0')}".encode()).hexdigest(),
                        "filename": fname,
                        "video": str(cdir / "video.mp4"),
                        "cover": str(cdir / "cover.jpg"),
                        "drive_file_id": fid,
                        "drive_cover_file_id": cover_fid,
                        "drive_size": int(f.get("size") or 0),
                        "drive_backed_up_at": f.get("modifiedTime") or datetime.now(timezone.utc).isoformat(),
                        "backend": "direct",
                        "origin": "google-drive",
                        "state": "ready",
                        "error": "",
                        "platforms": default_platforms,
                        "results": {p: {"state": "ready"} for p in default_platforms},
                        "visibility": "public",
                        "cover_time": 1.0,
                        "created_at": f.get("modifiedTime") or datetime.now(timezone.utc).isoformat(),
                        "info": {"width": 1080, "height": 1920, "duration": 0.0, "size": int(f.get("size") or 0)},
                        "metadata": {
                            "title": yt_title,
                            "youtube_title": yt_title,
                            "description": yt_desc,
                            "instagram_title": ig_cap,
                            "tiktok_title": tt_cap,
                            "cover_text": yt_title.split("#")[0].strip()[:52],
                            "category": "Entertainment",
                        },
                        "studio_provenance": {"campaign": camp} if camp else {},
                    }
                    try:
                        self.store.add(clip)
                        local_by_id[cid] = clip
                        local_by_name[fname] = clip
                        imported_clips += 1
                    except Exception:
                        pass

                self.last_sync_at = datetime.now(timezone.utc).isoformat()
                self.last_error = ""
                if restored_clips or imported_clips or restored_vault:
                    self._log(f"Drive restore complete: restored={restored_clips}, imported={imported_clips}, vault={restored_vault}")
                    self._state_dirty.set()
                return {
                    "ok": True,
                    "restored_clips": restored_clips,
                    "imported_clips": imported_clips,
                    "restored_vault": restored_vault,
                    "total_clips": len(self.store.clips()),
                }
        except Exception as exc:
            self.last_error = str(exc)
            self._log(f"Drive restore failed: {exc}")
            return {"ok": False, "error": str(exc)}
        finally:
            self.restoring = False
            self._boot_restore_done = True

    def trigger_sync_async(self):
        if not self.configured():
            return
        self.start_worker()
        threading.Thread(target=self.restore_and_sync_now, daemon=True, name="drive-restore").start()

    def _fetch_drive_thumbnail(self, file_id: str, dest: Path) -> bool:
        try:
            r = requests.get(
                f"{DRIVE_API}/files/{file_id}",
                headers=self._auth_headers(),
                params={"fields": "thumbnailLink", "supportsAllDrives": "true"},
                timeout=15,
            )
            if r.status_code >= 400:
                return False
            link = (r.json() or {}).get("thumbnailLink") or ""
            if not link:
                return False
            hi_link = re.sub(r"=s\d+$", "=s720", link)
            img = requests.get(hi_link, headers=self._auth_headers(), timeout=20)
            if img.status_code >= 400 or len(img.content) < 512:
                img = requests.get(link, headers=self._auth_headers(), timeout=20)
            if img.status_code >= 400 or len(img.content) < 512:
                return False
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".jpg.part")
            try:
                from io import BytesIO
                from PIL import Image, ImageEnhance, ImageFilter
                with Image.open(BytesIO(img.content)) as im:
                    rgb = im.convert("RGB")
                    rgb = ImageEnhance.Brightness(rgb).enhance(1.03)
                    rgb = ImageEnhance.Contrast(rgb).enhance(1.10)
                    rgb = ImageEnhance.Color(rgb).enhance(1.16)
                    rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.1, percent=120, threshold=3))
                    rgb.save(tmp, format="JPEG", quality=92, optimize=True)
            except Exception:
                tmp.write_bytes(img.content)
            os.replace(tmp, dest)
            return True
        except Exception:
            return False

    def _prune_local_video_cache(self, keep_clip_id: str = ""):
        """Evict oldest cached Drive-backed MP4s when local /tmp cache exceeds max_local_cache_bytes."""
        try:
            active_states = {"preparing", "submitting", "processing"}
            candidates: list[tuple[float, int, Path, str]] = []
            total = 0
            for c in self.store.clips():
                cid = str(c.get("id") or "")
                if not c.get("drive_file_id"):
                    continue
                vpath = Path(c.get("video") or "")
                if not vpath.is_file():
                    continue
                try:
                    st = vpath.stat()
                except OSError:
                    continue
                total += st.st_size
                if cid == keep_clip_id or c.get("state") in active_states:
                    continue
                candidates.append((st.st_mtime, st.st_size, vpath, cid))
            if total <= self.max_local_cache_bytes:
                return
            candidates.sort(key=lambda item: item[0])
            evicted = 0
            freed = 0
            for _mtime, sz, vpath, cid in candidates:
                if total <= self.max_local_cache_bytes:
                    break
                try:
                    # Only unlink if we can grab clip lock without blocking an active stream/edit
                    lk = self._clip_lock(cid)
                    if not lk.acquire(blocking=False):
                        continue
                    try:
                        vpath.unlink(missing_ok=True)
                        total -= sz
                        freed += sz
                        evicted += 1
                    finally:
                        lk.release()
                except OSError:
                    pass
            if evicted:
                self._log(
                    f"Pruned {evicted} cached Drive MP4(s) ({freed / (1024 * 1024):.1f} MB freed; cache now {total / (1024 * 1024):.1f} MB)"
                )
        except Exception as exc:
            self._log(f"Local cache prune skipped: {exc}")

    def ensure_cover_local(self, clip: dict) -> dict:
        """Fetch crisp pre-rendered peak-action cover JPEG (or Drive thumbnail) without downloading the full MP4."""
        if not clip or not (clip.get("drive_cover_file_id") or clip.get("drive_file_id")):
            return clip
        cid = clip["id"]
        cpath = Path(clip.get("cover") or (self.data / "clips" / cid / "cover.jpg"))
        if cpath.is_file():
            return clip
        if not self.configured():
            return clip
        with self._clip_lock(cid):
            fresh = self.store.get(cid) or clip
            cpath = Path(fresh.get("cover") or (self.data / "clips" / cid / "cover.jpg"))
            if cpath.is_file():
                return fresh
            if not fresh.get("custom_cover"):
                if fresh.get("drive_cover_file_id"):
                    try:
                        raw_cov = self._download_bytes(fresh["drive_cover_file_id"])
                        if raw_cov and len(raw_cov) > 512:
                            cpath.parent.mkdir(parents=True, exist_ok=True)
                            tmp = cpath.with_suffix(".jpg.part")
                            tmp.write_bytes(raw_cov)
                            os.replace(tmp, cpath)
                            fresh["cover"] = str(cpath)
                            self.store.save(fresh)
                            return fresh
                    except Exception:
                        pass
                if fresh.get("drive_file_id") and self._fetch_drive_thumbnail(fresh["drive_file_id"], cpath):
                    fresh["cover"] = str(cpath)
                    self.store.save(fresh)
                    return fresh
        # Fallback (or custom_cover after restart): download MP4 and render cover at saved cover_time
        return self.ensure_clip_local(clip, need_cover=True)

    def ensure_clip_local(self, clip: dict, need_cover: bool = False) -> dict:
        """Lazily download a Drive-backed clip MP4 (and generate cover if missing) on demand."""
        if not clip or not clip.get("drive_file_id"):
            return clip
        cid = clip["id"]
        vpath = Path(clip.get("video") or (self.data / "clips" / cid / "video.mp4"))
        cpath = Path(clip.get("cover") or (self.data / "clips" / cid / "cover.jpg"))
        if vpath.is_file() and (not need_cover or cpath.is_file()):
            try:
                os.utime(vpath, None)
            except OSError:
                pass
            return clip
        if not self.configured():
            return clip
        downloaded = False
        with self._clip_lock(cid):
            fresh = self.store.get(cid) or clip
            vpath = Path(fresh.get("video") or (self.data / "clips" / cid / "video.mp4"))
            cpath = Path(fresh.get("cover") or (self.data / "clips" / cid / "cover.jpg"))
            if not vpath.is_file():
                self._download_to_file(fresh["drive_file_id"], vpath)
                fresh["video"] = str(vpath)
                downloaded = True
            else:
                try:
                    os.utime(vpath, None)
                except OSError:
                    pass
            if downloaded or not (fresh.get("info") or {}).get("duration"):
                try:
                    from content import probe
                    fresh["info"] = probe(str(vpath))
                except Exception:
                    pass
            if need_cover and not cpath.is_file() and vpath.is_file():
                try:
                    from content import make_cover
                    cpath.parent.mkdir(parents=True, exist_ok=True)
                    sel = fresh.get("thumbnail_selection") or {}
                    plain_flag = bool(sel.get("plain", False))
                    cover_text = (
                        ""
                        if plain_flag
                        else (
                            fresh.get("metadata", {}).get("cover_text")
                            or fresh.get("metadata", {}).get("youtube_title")
                            or ""
                        )
                    )
                    made_time = make_cover(
                        str(vpath),
                        cpath.parent,
                        fresh.get("info", {}),
                        cover_text,
                        selected=float(fresh.get("cover_time") or 1.0),
                        plain=plain_flag,
                        auto_plain_on_banner=not plain_flag,
                    )
                    gen_cover = cpath.parent / "cover.jpg"
                    if gen_cover.is_file():
                        if gen_cover != cpath:
                            os.replace(gen_cover, cpath)
                        fresh["cover"] = str(cpath)
                        fresh["cover_time"] = made_time
                except Exception as exc:
                    self._log(f"Cover generation fallback failed for {cid}: {exc}")
            self.store.save(fresh)
        if downloaded:
            self._prune_local_video_cache(keep_clip_id=cid)
        return fresh
