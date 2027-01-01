"""SQLite records and Windows user-bound encrypted API key storage."""

import ctypes
import json
import os
import sqlite3
from contextlib import contextmanager
import threading
import copy
from pathlib import Path


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "publisher.sqlite3"
        with self.connect() as db:
            db.executescript(
                "CREATE TABLE IF NOT EXISTS clips (id TEXT PRIMARY KEY, hash TEXT UNIQUE, state TEXT, body TEXT); CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, body TEXT);"
            )

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def clips(self):
        with self.connect() as db:
            return [
                json.loads(r["body"])
                for r in db.execute("SELECT body FROM clips ORDER BY rowid DESC")
            ]

    def get(self, id):
        with self.connect() as db:
            row = db.execute("SELECT body FROM clips WHERE id=?", (id,)).fetchone()
            return json.loads(row["body"]) if row else None

    def add(self, clip):
        with self.connect() as db:
            db.execute(
                "INSERT INTO clips VALUES (?,?,?,?)",
                (clip["id"], clip["hash"], clip["state"], json.dumps(clip)),
            )

    def save(self, clip):
        with self.connect() as db:
            db.execute(
                "UPDATE clips SET state=?,body=? WHERE id=?",
                (clip["state"], json.dumps(clip), clip["id"]),
            )

    def claim(self, id):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM clips WHERE id=?", (id,)).fetchone()
            if not row:
                return None
            clip = json.loads(row["body"])
            if clip["state"] not in ("ready", "blocked"):
                return None
            clip["state"] = "submitting"
            db.execute(
                "UPDATE clips SET state=?,body=? WHERE id=?",
                ("submitting", json.dumps(clip), id),
            )
            return clip

    def claim_scheduled(self, id, now):
        """Claim a due schedule once, including across CutVelo processes."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM clips WHERE id=?", (id,)).fetchone()
            if not row:
                return None
            clip = json.loads(row["body"])
            if clip["state"] != "scheduled" or clip["scheduled_at"] > now:
                return None
            clip["state"] = "submitting"
            db.execute("UPDATE clips SET state=?,body=? WHERE id=?",
                       ("submitting", json.dumps(clip), id))
            return clip

    def settings(self):
        with self.connect() as db:
            row = db.execute("SELECT body FROM settings WHERE id=1").fetchone()
            return (
                json.loads(row["body"])
                if row
                else {
                    "backend": "direct",
                    "armed": False,
                    "auto": False,
                    "platforms": ["youtube", "instagram"],
                }
            )

    def remove(self, id):
        with self.connect() as db:
            db.execute("DELETE FROM clips WHERE id=?", (id,))

    def remove_by_states(self, states):
        """Delete all clips whose state is in *states*. Returns the removed ids."""
        placeholders = ",".join("?" * len(states))
        with self.connect() as db:
            rows = db.execute(
                f"SELECT id FROM clips WHERE state IN ({placeholders})", tuple(states)
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                db.execute(
                    f"DELETE FROM clips WHERE state IN ({placeholders})", tuple(states)
                )
            return ids

    def save_settings(self, value):
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES (1,?)", (json.dumps(value),)
            )


class Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def protect(value, decrypt=False):
    if os.name != "nt":
        raise ValueError("Windows credential encryption is unavailable on this OS.")
    buf = ctypes.create_string_buffer(value)
    source = Blob(len(value), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    dest = Blob()
    crypt = ctypes.windll.crypt32
    if decrypt:
        ok = crypt.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, 1, ctypes.byref(dest)
        )
    else:
        ok = crypt.CryptProtectData(
            ctypes.byref(source),
            "Social Publisher",
            None,
            None,
            None,
            1,
            ctypes.byref(dest),
        )
    if not ok:
        raise ValueError("Windows could not encrypt or decrypt the saved API key.")
    try:
        return ctypes.string_at(dest.data, dest.size)
    finally:
        ctypes.windll.kernel32.LocalFree(dest.data)


class Vault:
    """Encrypted account tokens and resumable URLs; never exposed in public receipts."""

    def __init__(self, directory):
        self.path = Path(directory) / "direct-credentials.enc"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.on_change = None

    def _fernet(self):
        import base64
        import hashlib
        from cryptography.fernet import Fernet

        secret = (
            os.environ.get("RELAY_SECRET_KEY", "").strip()
            or os.environ.get("RELAY_CLOUD_TOKEN", "").strip()
        )
        if not secret:
            key_file = self.path.parent / ".vault.key"
            if key_file.is_file():
                secret = key_file.read_text(encoding="utf-8").strip()
            else:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                secret = Fernet.generate_key().decode("ascii")
                tmp = key_file.with_suffix(".tmp")
                tmp.write_text(secret, encoding="utf-8")
                tmp.chmod(0o600)
                os.replace(tmp, key_file)
        try:
            return Fernet(secret.encode("utf-8"))
        except Exception:
            # Render generateValue / user passphrases aren't raw 32-byte urlsafe-base64 keys;
            # deterministically derive a valid Fernet key via SHA-256.
            derived = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
            return Fernet(derived)

    def crypt(self, value, decrypt=False):
        if os.name == "nt":
            return protect(value, decrypt)
        f = self._fernet()
        return f.decrypt(value) if decrypt else f.encrypt(value)

    def _read(self):
        return (
            json.loads(self.crypt(self.path.read_bytes(), True))
            if self.path.exists()
            else {}
        )

    def get(self, name, default=None):
        with self.lock:
            return copy.deepcopy(self._read().get(name, default))

    def set(self, name, value):
        cb = None
        with self.lock:
            values = self._read()
            if value is None:
                values.pop(name, None)
            else:
                values[name] = value
            temporary = self.path.with_suffix(".tmp")
            temporary.write_bytes(self.crypt(json.dumps(values).encode()))
            if os.name != "nt":
                temporary.chmod(0o600)
            os.replace(temporary, self.path)
            cb = self.on_change
        if callable(cb):
            try:
                cb()
            except Exception:
                pass
