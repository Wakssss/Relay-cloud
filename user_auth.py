"""Concrete CutVelo Customer Authentication (Email/Password + Apple & Google Sign-In backup endpoints).

Uses Python standard library PBKDF2-HMAC-SHA256 password hashing + SQLite sessions inside `store`.
Apple Sign-In (`POST /api/auth/apple`) and Google Sign-In (`POST /api/auth/google`) are built and
ready to activate as soon as `APPLE_CLIENT_ID` / `GOOGLE_CLIENT_ID` env vars are configured.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from flask import jsonify, redirect, request

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HANDLE_RE = re.compile(r"^@[a-z0-9_.-]{2,30}$", re.I)
_PBKDF2_ITERS = 150_000
_SESSION_DAYS = 90


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash_password(password: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERS)
    return f"pbkdf2_sha256${_PBKDF2_ITERS}${salt.hex()}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        alg, iters_s, salt_hex, expected_hex = stored.split("$", 3)
        if alg != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iters_s),
        )
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def _normalize_handle(raw: str, fallback_email: str = "") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "", str(raw or "").strip().lstrip("@"))
    if len(cleaned) < 2 and fallback_email:
        cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "", fallback_email.split("@")[0])
    if len(cleaned) < 2:
        cleaned = "creator" + secrets.token_hex(2)
    return "@" + cleaned[:30]


def _public_user(row) -> dict:
    return {
        "id": row["id"],
        "handle": row["handle"],
        "email": row["email"],
        "provider": row["provider"],
        "display_name": row["display_name"] or row["handle"],
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
    }


def _decode_jwt_payload(jwt_token: str) -> dict:
    parts = str(jwt_token or "").split(".")
    if len(parts) < 2:
        raise ValueError("Invalid identity token format.")
    payload_b64 = parts[1]
    pad = "=" * ((4 - len(payload_b64) % 4) % 4)
    raw = base64.urlsafe_b64decode(payload_b64 + pad)
    return json.loads(raw.decode("utf-8"))


_APPLE_JWKS_LOCK = threading.Lock()
_APPLE_JWKS_CACHE: dict[str, object] = {"keys": [], "fetched_at": 0.0}
_APPLE_JWKS_TTL_SEC = 6 * 3600


def _b64url_decode(segment: str) -> bytes:
    s = str(segment or "")
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _fetch_apple_jwks(force_refresh: bool = False) -> list[dict]:
    now = time.monotonic()
    with _APPLE_JWKS_LOCK:
        cached = _APPLE_JWKS_CACHE.get("keys") or []
        fetched_at = float(_APPLE_JWKS_CACHE.get("fetched_at") or 0.0)
        if not force_refresh and cached and (now - fetched_at) < _APPLE_JWKS_TTL_SEC:
            return list(cached)
    req = urllib.request.Request("https://appleid.apple.com/auth/keys", headers={"User-Agent": "CutVelo/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            jwks = json.loads(resp.read().decode("utf-8"))
        keys = list(jwks.get("keys") or [])
    except Exception as exc:
        raise ValueError(f"Could not reach Apple key server to verify signature: {exc}") from None
    if not keys:
        raise ValueError("Apple key server returned no signing keys.")
    with _APPLE_JWKS_LOCK:
        _APPLE_JWKS_CACHE["keys"] = keys
        _APPLE_JWKS_CACHE["fetched_at"] = now
    return keys


def _verify_rs256_jwk_signature(signing_input: bytes, signature: bytes, jwk: dict) -> None:
    """Cryptographically verify a JWT RS256 signature against an RSA JWK (`n`, `e`)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.exceptions import InvalidSignature

    if jwk.get("kty") != "RSA" or not jwk.get("n") or not jwk.get("e"):
        raise ValueError("Apple signing key is not a valid RSA key.")
    n = int.from_bytes(_b64url_decode(jwk["n"]), "big")
    e = int.from_bytes(_b64url_decode(jwk["e"]), "big")
    pub_key = rsa.RSAPublicNumbers(e, n).public_key()
    try:
        pub_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise ValueError("Apple identity token signature verification failed.") from None


def _verify_apple_identity_token(identity_token: str, expected_aud: str, jwks_override: list[dict] | None = None) -> dict:
    """Cryptographically verify Apple Sign-In JWT (RS256 signature against Apple JWKS + iss, aud, exp, sub)."""
    parts = str(identity_token or "").split(".")
    if len(parts) != 3:
        raise ValueError("Invalid Apple identity token.")
    try:
        header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
        claims = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        sig_bytes = _b64url_decode(parts[2])
    except Exception:
        raise ValueError("Malformed Apple identity token.") from None

    if header.get("alg") != "RS256":
        raise ValueError("Apple identity token must use RS256 signing.")
    kid = str(header.get("kid") or "").strip()
    if not kid:
        raise ValueError("Apple identity token is missing key ID (kid).")

    keys = list(jwks_override) if jwks_override is not None else _fetch_apple_jwks(force_refresh=False)
    jwk = next((k for k in keys if str(k.get("kid") or "") == kid), None)
    if jwk is None and jwks_override is None:
        keys = _fetch_apple_jwks(force_refresh=True)
        jwk = next((k for k in keys if str(k.get("kid") or "") == kid), None)
    if jwk is None:
        raise ValueError("Apple token signing key is not recognized.")

    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    _verify_rs256_jwk_signature(signing_input, sig_bytes, jwk)

    if claims.get("iss") != "https://appleid.apple.com":
        raise ValueError("Apple token issuer mismatch.")
    aud = claims.get("aud")
    allowed = [a.strip() for a in expected_aud.split(",") if a.strip()]
    if aud not in allowed:
        raise ValueError("Apple token audience mismatch.")
    exp = int(claims.get("exp") or 0)
    if exp < int(datetime.now(timezone.utc).timestamp()):
        raise ValueError("Apple identity token has expired.")
    sub = str(claims.get("sub") or "").strip()
    if not sub:
        raise ValueError("Apple identity token missing subject.")

    return {"sub": sub, "email": str(claims.get("email") or "").strip().lower()}


def _verify_google_id_token(id_token: str, expected_aud: str) -> dict:
    """Verify a Google Sign-In ID token via Google's official tokeninfo endpoint."""
    url = "https://oauth2.googleapis.com/tokeninfo?id_token=" + urllib.parse.quote(str(id_token or "").strip())
    req = urllib.request.Request(url, headers={"User-Agent": "CutVelo/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            info = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError:
        raise ValueError("Google ID token is invalid or expired.") from None
    except urllib.error.URLError as exc:
        raise ValueError(f"Could not reach Google verification server: {exc.reason}") from None

    allowed = [a.strip() for a in expected_aud.split(",") if a.strip()]
    if allowed and info.get("aud") not in allowed:
        raise ValueError("Google token audience mismatch.")
    sub = str(info.get("sub") or "").strip()
    if not sub:
        raise ValueError("Google token missing subject.")
    return {
        "sub": sub,
        "email": str(info.get("email") or "").strip().lower(),
        "name": str(info.get("name") or "").strip(),
    }


def install_user_auth(app, store):
    """Register customer authentication tables and REST endpoints on Flask `app`."""
    with store.connect() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                handle TEXT NOT NULL,
                handle_lower TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT 'email',
                provider_sub TEXT DEFAULT '',
                display_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                last_login_at TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_sessions (
                token TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            )
            """
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_provider_sub ON users(provider, provider_sub)"
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS social_account_claims (
                platform TEXT NOT NULL,
                account_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                user_handle TEXT NOT NULL DEFAULT '',
                account_name TEXT NOT NULL DEFAULT '',
                claimed_at TEXT NOT NULL,
                PRIMARY KEY (platform, account_id)
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS password_resets (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                email TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_plans (
                user_id TEXT PRIMARY KEY,
                plan_id TEXT NOT NULL DEFAULT 'free',
                source TEXT NOT NULL DEFAULT 'app',
                updated_at TEXT NOT NULL
            )
            """
        )

    def _create_session(db, user_id: str) -> str:
        tok = "cvu_" + secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        exp = now + timedelta(days=_SESSION_DAYS)
        db.execute(
            "INSERT INTO user_sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (tok, user_id, now.isoformat(), exp.isoformat()),
        )
        return tok

    def _extract_user_token() -> str:
        from security_guard import is_media_query_token_path
        tok = (request.headers.get("X-User-Token") or "").strip()
        if tok:
            return tok
        auth = (request.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            cand = auth[7:].strip()
            if cand.startswith("cvu_"):
                return cand
        if request.method in ("GET", "HEAD") and is_media_query_token_path(request.path):
            q = (request.args.get("token") or "").strip()
            if q.startswith("cvu_"):
                return q
        return ""

    def _lookup_session_user(token: str):
        if not token:
            return None
        with store.connect() as db:
            row = db.execute(
                """
                SELECT u.*, s.expires_at
                FROM user_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ?
                """,
                (token,),
            ).fetchone()
            if not row:
                return None
            try:
                if datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
                    db.execute("DELETE FROM user_sessions WHERE token = ?", (token,))
                    return None
            except Exception:
                pass
            return row

    def resolve_current_user():
        row = _lookup_session_user(_extract_user_token())
        return dict(row) if row else None

    def claim_social_account(platform: str, account_id: str, user: dict, account_name: str = ""):
        plat = str(platform or "").strip().lower()
        aid = str(account_id or "").strip()
        uid = str((user or {}).get("id") or "").strip()
        uhandle = str((user or {}).get("handle") or "").strip()
        if not plat or not aid or not uid:
            return
        label = "YouTube channel" if plat == "youtube" else "Instagram account"
        now = _now_iso()
        with store.connect() as db:
            existing = db.execute(
                "SELECT user_id, user_handle FROM social_account_claims WHERE platform = ? AND account_id = ?",
                (plat, aid),
            ).fetchone()
            if existing and str(existing["user_id"]) != uid:
                raise ValueError(
                    f"This {label} is already connected to another CutVelo account. Disconnect it there first."
                )
            db.execute(
                """
                INSERT INTO social_account_claims (platform, account_id, user_id, user_handle, account_name, claimed_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, account_id) DO UPDATE SET
                    user_handle = excluded.user_handle,
                    account_name = excluded.account_name
                """,
                (plat, aid, uid, uhandle, str(account_name or ""), now),
            )

    def release_social_account(platform: str, account_id: str | None, user_id: str | None = None):
        plat = str(platform or "").strip().lower()
        aid = str(account_id or "").strip()
        uid = str(user_id or "").strip()
        if not plat:
            return
        with store.connect() as db:
            if aid and uid:
                db.execute(
                    "DELETE FROM social_account_claims WHERE platform = ? AND account_id = ? AND user_id = ?",
                    (plat, aid, uid),
                )
            elif aid:
                db.execute(
                    "DELETE FROM social_account_claims WHERE platform = ? AND account_id = ?",
                    (plat, aid),
                )
            elif uid:
                db.execute(
                    "DELETE FROM social_account_claims WHERE platform = ? AND user_id = ?",
                    (plat, uid),
                )
            else:
                db.execute("DELETE FROM social_account_claims WHERE platform = ?", (plat,))

    def owned_account_ids(platform: str, user_id: str) -> set[str]:
        plat = str(platform or "").strip().lower()
        uid = str(user_id or "").strip()
        if not plat or not uid:
            return set()
        with store.connect() as db:
            rows = db.execute(
                "SELECT account_id FROM social_account_claims WHERE platform = ? AND user_id = ?",
                (plat, uid),
            ).fetchall()
        return {str(r["account_id"]) for r in rows if r["account_id"]}

    app.extensions["user_auth"] = {
        "resolve_current_user": resolve_current_user,
        "claim_social_account": claim_social_account,
        "release_social_account": release_social_account,
        "owned_account_ids": owned_account_ids,
    }

    def _upsert_oauth_user(provider: str, sub: str, email: str, display_name: str = ""):
        now = _now_iso()
        with store.connect() as db:
            row = db.execute(
                "SELECT * FROM users WHERE provider = ? AND provider_sub = ?",
                (provider, sub),
            ).fetchone()
            if not row and email:
                row = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
                if row:
                    db.execute(
                        "UPDATE users SET provider_sub = ?, last_login_at = ? WHERE id = ?",
                        (sub, now, row["id"]),
                    )
                    row = db.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
            if not row:
                uid = uuid.uuid4().hex
                safe_email = email or f"{provider}_{sub[:12]}@users.cutvelo.app"
                base_handle = _normalize_handle(display_name, safe_email)
                handle = base_handle
                suffix = 1
                while db.execute("SELECT 1 FROM users WHERE handle_lower = ?", (handle.lower(),)).fetchone():
                    suffix += 1
                    handle = f"{base_handle[:25]}{suffix}"
                db.execute(
                    """
                    INSERT INTO users (id, handle, handle_lower, email, password_hash, provider, provider_sub, display_name, created_at, last_login_at)
                    VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?)
                    """,
                    (uid, handle, handle.lower(), safe_email, provider, sub, display_name or handle, now, now),
                )
                row = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            else:
                db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now, row["id"]))
                row = db.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
            token = _create_session(db, row["id"])
        _persist_auth(immediate=True)
        return token, _public_user(row)

    def _persist_auth(immediate: bool = False):
        ds = app.config.get("DRIVE_SYNC")
        if not ds:
            return
        if immediate:
            try:
                ds.backup_state_now(force=True)
                return
            except Exception:
                pass
        try:
            ds.mark_state_dirty()
        except Exception:
            pass

    @app.get("/api/auth/providers")
    def auth_providers():
        apple_id = os.environ.get("APPLE_CLIENT_ID", "").strip()
        google_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
        return jsonify(
            ok=True,
            email=True,
            apple={"configured": bool(apple_id)},
            google={"configured": bool(google_id)},
        )

    @app.post("/api/auth/signup")
    def auth_signup():
        from security_guard import flask_rate_limit
        limited = flask_rate_limit(
            request, jsonify, "auth_signup", limit=6, window_sec=900,
            message="Too many sign-up attempts from this network. Please wait a few minutes.",
        )
        if limited is not None:
            return limited
        body = request.get_json(silent=True) or {}
        email = str(body.get("email") or "").strip().lower()
        password = str(body.get("password") or "")
        raw_handle = str(body.get("handle") or "").strip()

        if not _EMAIL_RE.match(email):
            return jsonify(ok=False, error="Enter a valid email address."), 400
        if len(password) < 6:
            return jsonify(ok=False, error="Password must be at least 6 characters."), 400

        handle = _normalize_handle(raw_handle, email)
        if not _HANDLE_RE.match(handle):
            return jsonify(ok=False, error="Handle must be 2–30 letters, numbers, dots, or underscores."), 400

        now = _now_iso()
        uid = uuid.uuid4().hex
        pw_hash = _hash_password(password)

        with store.connect() as db:
            if db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                return jsonify(ok=False, error="An account with that email already exists. Try Log In."), 409
            if db.execute("SELECT 1 FROM users WHERE handle_lower = ?", (handle.lower(),)).fetchone():
                return jsonify(ok=False, error=f"{handle} is already taken. Try another handle."), 409
            db.execute(
                """
                INSERT INTO users (id, handle, handle_lower, email, password_hash, provider, provider_sub, display_name, created_at, last_login_at)
                VALUES (?, ?, ?, ?, ?, 'email', '', ?, ?, ?)
                """,
                (uid, handle, handle.lower(), email, pw_hash, handle, now, now),
            )
            token = _create_session(db, uid)
            row = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()

        _persist_auth(immediate=True)
        return jsonify(ok=True, token=token, user=_public_user(row)), 201

    @app.post("/api/auth/login")
    def auth_login():
        from security_guard import flask_rate_limit
        limited = flask_rate_limit(
            request, jsonify, "auth_login", limit=12, window_sec=300,
            message="Too many login attempts. Please wait a few minutes and try again.",
        )
        if limited is not None:
            return limited
        body = request.get_json(silent=True) or {}
        identifier = str(body.get("email") or body.get("identifier") or "").strip().lower()
        password = str(body.get("password") or "")

        if not identifier or not password:
            return jsonify(ok=False, error="Enter your email and password."), 400

        with store.connect() as db:
            if "@" in identifier and not identifier.startswith("@"):
                row = db.execute("SELECT * FROM users WHERE email = ?", (identifier,)).fetchone()
            else:
                hl = identifier if identifier.startswith("@") else "@" + identifier
                row = db.execute("SELECT * FROM users WHERE handle_lower = ?", (hl,)).fetchone()

            if not row or not row["password_hash"] or not _verify_password(password, row["password_hash"]):
                return jsonify(ok=False, error="Incorrect email or password."), 401

            now = _now_iso()
            db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now, row["id"]))
            token = _create_session(db, row["id"])
            row = db.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()

        _persist_auth(immediate=False)
        return jsonify(ok=True, token=token, user=_public_user(row))

    @app.get("/api/auth/me")
    def auth_me():
        tok = _extract_user_token()
        row = _lookup_session_user(tok)
        if not row:
            return jsonify(ok=False, error="Not signed in."), 401
        return jsonify(ok=True, user=_public_user(row))

    @app.post("/api/auth/logout")
    def auth_logout():
        tok = _extract_user_token()
        if tok:
            with store.connect() as db:
                db.execute("DELETE FROM user_sessions WHERE token = ?", (tok,))
            _persist_auth(immediate=False)
        return jsonify(ok=True)

    def _send_reset_email(to_email: str, code: str) -> bool:
        import smtplib
        from email.message import EmailMessage
        host = (os.environ.get("SMTP_HOST") or os.environ.get("RELAY_SMTP_HOST") or "").strip()
        port = int(os.environ.get("SMTP_PORT") or os.environ.get("RELAY_SMTP_PORT") or "587")
        user = (os.environ.get("SMTP_USER") or os.environ.get("RELAY_SMTP_USER") or "").strip()
        pwd = (os.environ.get("SMTP_PASS") or os.environ.get("RELAY_SMTP_PASS") or "").strip()
        sender = (os.environ.get("SMTP_FROM") or user or "noreply@cutvelo.app").strip()
        if not (host and user and pwd):
            return False
        msg = EmailMessage()
        msg["Subject"] = f"Your CutVelo Password Reset Code: {code}"
        msg["From"] = sender
        msg["To"] = to_email
        msg.set_content(
            f"Your CutVelo verification code is: {code}\n\n"
            "Enter this 6-digit code in the CutVelo app to set a new password. It expires in 15 minutes."
        )
        with smtplib.SMTP(host, port, timeout=12) as srv:
            srv.starttls()
            srv.login(user, pwd)
            srv.send_message(msg)
        return True

    @app.post("/api/auth/forgot-password")
    def auth_forgot_password():
        from security_guard import flask_rate_limit
        limited = flask_rate_limit(
            request, jsonify, "auth_forgot", limit=5, window_sec=900,
            message="Too many password reset requests. Please wait a few minutes.",
        )
        if limited is not None:
            return limited
        body = request.get_json(silent=True) or {}
        email = str(body.get("email") or "").strip().lower()
        if not _EMAIL_RE.match(email):
            return jsonify(ok=False, error="Enter the email address for your CutVelo account."), 400
        with store.connect() as db:
            row = db.execute("SELECT id, email, provider FROM users WHERE email = ?", (email,)).fetchone()
            if not row:
                # Generic success prevents email enumeration
                return jsonify(
                    ok=True,
                    sent=False,
                    message="If an account matches that email, a 6-digit reset code has been prepared.",
                )
            code = f"{secrets.randbelow(900000) + 100000}"
            code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
            exp = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
            db.execute("DELETE FROM password_resets WHERE user_id = ?", (row["id"],))
            db.execute(
                "INSERT INTO password_resets (id, user_id, email, code_hash, expires_at, used) VALUES (?, ?, ?, ?, ?, 0)",
                (uuid.uuid4().hex, row["id"], email, code_hash, exp),
            )
        sent = False
        try:
            sent = _send_reset_email(email, code)
        except Exception:
            sent = False
        if not sent:
            return jsonify(
                ok=True,
                sent=False,
                smtp_configured=False,
                message="Email delivery isn't configured on this server yet (add SMTP_HOST, SMTP_USER, SMTP_PASS in Render) — if you signed up with Google, tap the Google button to sign back in.",
            )
        return jsonify(ok=True, sent=True, smtp_configured=True, message="We sent a 6-digit reset code to your email.")

    @app.post("/api/auth/reset-password")
    def auth_reset_password():
        from security_guard import flask_rate_limit
        limited = flask_rate_limit(
            request, jsonify, "auth_reset", limit=8, window_sec=900,
            message="Too many reset code attempts. Please wait a few minutes.",
        )
        if limited is not None:
            return limited
        body = request.get_json(silent=True) or {}
        email = str(body.get("email") or "").strip().lower()
        code = re.sub(r"\D+", "", str(body.get("code") or ""))
        new_password = str(body.get("password") or "")
        if not _EMAIL_RE.match(email):
            return jsonify(ok=False, error="Enter a valid email address."), 400
        if len(code) != 6:
            return jsonify(ok=False, error="Enter the 6-digit reset code."), 400
        if len(new_password) < 6:
            return jsonify(ok=False, error="New password must be at least 6 characters."), 400
        code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        now_iso = _now_iso()
        with store.connect() as db:
            pr = db.execute(
                "SELECT * FROM password_resets WHERE email = ? AND code_hash = ? AND used = 0",
                (email, code_hash),
            ).fetchone()
            if not pr:
                return jsonify(ok=False, error="Invalid or already-used reset code."), 400
            try:
                if datetime.fromisoformat(pr["expires_at"]) < datetime.now(timezone.utc):
                    return jsonify(ok=False, error="Reset code has expired. Request a new one."), 400
            except Exception:
                pass
            pw_hash = _hash_password(new_password)
            db.execute("UPDATE users SET password_hash = ?, last_login_at = ? WHERE id = ?", (pw_hash, now_iso, pr["user_id"]))
            db.execute("UPDATE password_resets SET used = 1 WHERE id = ?", (pr["id"],))
            db.execute("DELETE FROM user_sessions WHERE user_id = ?", (pr["user_id"],))
            token = _create_session(db, pr["user_id"])
            row = db.execute("SELECT * FROM users WHERE id = ?", (pr["user_id"],)).fetchone()
        _persist_auth(immediate=True)
        return jsonify(ok=True, token=token, user=_public_user(row))

    @app.route("/api/auth/delete", methods=["POST", "DELETE"])
    @app.route("/api/auth/account", methods=["DELETE"])
    def auth_delete_account():
        """Permanently delete the signed-in customer's CutVelo account & all associated data (App Store compliant)."""
        tok = _extract_user_token()
        row = _lookup_session_user(tok)
        if not row:
            return jsonify(ok=False, error="Sign in to your account before deleting it."), 401
        uid = str(row["id"])
        vault = app.config.get("VAULT")
        # 1. Release & remove any connected YT/IG accounts owned by this user
        try:
            from publisher import remove_platform_account
            for plat in ("youtube", "instagram"):
                owned = owned_account_ids(plat, uid)
                if vault:
                    for aid in owned:
                        remove_platform_account(vault, plat, aid)
                release_social_account(plat, None, uid)
        except Exception:
            pass
        # 2. Delete user-owned clips and studio sources
        try:
            for c in list(store.clips()):
                if str(c.get("owner_user_id") or "") == uid:
                    store.remove(c["id"])
        except Exception:
            pass
        try:
            cleanup_hook = app.extensions.get("delete_user_studio_sources")
            if cleanup_hook:
                cleanup_hook(uid)
        except Exception:
            pass
        # 3. Purge user rows, sessions, resets, plans, leaderboard entry
        with store.connect() as db:
            db.execute("DELETE FROM user_sessions WHERE user_id = ?", (uid,))
            db.execute("DELETE FROM password_resets WHERE user_id = ?", (uid,))
            db.execute("DELETE FROM user_plans WHERE user_id = ?", (uid,))
            try:
                db.execute("DELETE FROM leaderboard_entries WHERE user_key = ?", (f"u:{uid}",))
            except Exception:
                pass
            db.execute("DELETE FROM users WHERE id = ?", (uid,))
        ds = app.config.get("DRIVE_SYNC")
        if ds and hasattr(ds, "mark_explicit_disconnect"):
            ds.mark_explicit_disconnect()
        _persist_auth(immediate=True)
        return jsonify(ok=True, deleted=True)

    @app.get("/api/auth/plan")
    def auth_get_plan():
        row = _lookup_session_user(_extract_user_token())
        if not row:
            return jsonify(ok=True, plan_id="free", authenticated=False, revenuecat_configured=bool(os.environ.get("REVENUECAT_WEBHOOK_SECRET", "").strip()))
        with store.connect() as db:
            p = db.execute("SELECT plan_id, source, updated_at FROM user_plans WHERE user_id = ?", (row["id"],)).fetchone()
        return jsonify(
            ok=True,
            authenticated=True,
            plan_id=(p["plan_id"] if p else "free"),
            source=(p["source"] if p else "default"),
            updated_at=(p["updated_at"] if p else ""),
            revenuecat_configured=bool(os.environ.get("REVENUECAT_WEBHOOK_SECRET", "").strip()),
        )

    @app.post("/api/auth/revenuecat/webhook")
    def auth_revenuecat_webhook():
        """Ready-to-activate RevenueCat / Apple IAP subscription webhook."""
        secret = os.environ.get("REVENUECAT_WEBHOOK_SECRET", "").strip()
        if not secret:
            return jsonify(ok=False, configured=False, error="Set REVENUECAT_WEBHOOK_SECRET in Render Environment to activate live subscription sync."), 501
        auth_hdr = (request.headers.get("Authorization") or "").strip()
        if not hmac.compare_digest(auth_hdr, f"Bearer {secret}") and not hmac.compare_digest(auth_hdr, secret):
            return jsonify(ok=False, error="Unauthorized webhook signature."), 401
        body = request.get_json(silent=True) or {}
        ev = body.get("event") or {}
        app_user_id = str(ev.get("app_user_id") or "").strip()
        ev_type = str(ev.get("type") or "").upper()
        entitlements = [str(e).lower() for e in (ev.get("entitlement_ids") or [])]
        if not app_user_id:
            return jsonify(ok=True, ignored=True)
        if ev_type in ("EXPIRATION", "CANCELLATION", "BILLING_ISSUE"):
            plan_id = "free"
        elif "agency" in entitlements:
            plan_id = "agency"
        elif "pro" in entitlements or entitlements:
            plan_id = "pro"
        else:
            plan_id = "free"
        with store.connect() as db:
            db.execute(
                """
                INSERT INTO user_plans (user_id, plan_id, source, updated_at)
                VALUES (?, ?, 'revenuecat', ?)
                ON CONFLICT(user_id) DO UPDATE SET plan_id = excluded.plan_id, source = 'revenuecat', updated_at = excluded.updated_at
                """,
                (app_user_id, plan_id, _now_iso()),
            )
        _persist_auth(immediate=False)
        return jsonify(ok=True, user_id=app_user_id, plan_id=plan_id)

    @app.post("/api/auth/apple")
    def auth_apple():
        """Backup Apple Sign-In endpoint — activates immediately once APPLE_CLIENT_ID is set."""
        from security_guard import flask_rate_limit
        limited = flask_rate_limit(
            request, jsonify, "auth_apple", limit=12, window_sec=300,
            message="Too many Apple Sign-In attempts. Please wait a few minutes.",
        )
        if limited is not None:
            return limited
        apple_client_id = os.environ.get("APPLE_CLIENT_ID", "").strip()
        if not apple_client_id:
            return jsonify(
                ok=False,
                configured=False,
                error="Apple Sign-In activates once your Apple Developer account (APPLE_CLIENT_ID) is linked. Use Email Sign Up for now.",
            ), 501
        body = request.get_json(silent=True) or {}
        identity_token = str(body.get("identity_token") or "").strip()
        if not identity_token:
            return jsonify(ok=False, error="Missing Apple identity_token."), 400
        try:
            verified = _verify_apple_identity_token(identity_token, apple_client_id)
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 401

        full_name = str(body.get("full_name") or "").strip()
        email = verified["email"] or str(body.get("email") or "").strip().lower()
        token, user = _upsert_oauth_user("apple", verified["sub"], email, full_name)
        return jsonify(ok=True, token=token, user=user)

    @app.post("/api/auth/google")
    def auth_google():
        """Direct Google ID-token Sign-In endpoint."""
        from security_guard import flask_rate_limit
        limited = flask_rate_limit(
            request, jsonify, "auth_google", limit=12, window_sec=300,
            message="Too many Google Sign-In attempts. Please wait a few minutes.",
        )
        if limited is not None:
            return limited
        google_client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
        if not google_client_id:
            return jsonify(
                ok=False,
                configured=False,
                error="Google Sign-In activates once GOOGLE_CLIENT_ID is configured on the server. Use Email Sign Up for now.",
            ), 501
        body = request.get_json(silent=True) or {}
        id_token = str(body.get("id_token") or "").strip()
        if not id_token:
            return jsonify(ok=False, error="Missing Google id_token."), 400
        try:
            verified = _verify_google_id_token(id_token, google_client_id)
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 401

        token, user = _upsert_oauth_user("google", verified["sub"], verified["email"], verified.get("name", ""))
        return jsonify(ok=True, token=token, user=user)

    google_pending = {}
    google_lock = threading.Lock()

    def _google_redirect_out(return_url: str, params: dict):
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        if return_url:
            sep = "&" if "?" in return_url else "?"
            return redirect(f"{return_url}{sep}{qs}")
        msg = "Signed in to CutVelo! You can return to the app." if params.get("token") else (params.get("error") or "Sign-in cancelled.")
        return f"<!doctype html><html><body style='background:#0b110d;color:#f2f5f2;font-family:system-ui;padding:40px;text-align:center'><h2>CutVelo</h2><p>{msg}</p></body></html>"

    @app.post("/api/auth/google/start")
    def auth_google_start():
        """Start PKCE Google Sign-In OAuth flow for mobile & web."""
        client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
        client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
        if not (client_id and client_secret):
            return jsonify(
                ok=False,
                configured=False,
                error="Google Sign-In needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in Render Environment.",
            ), 501
        body = request.get_json(silent=True) or {}
        raw_ret = str(body.get("return_url") or "").strip()
        same_origin_app = request.host_url.rstrip("/") + "/app"
        return_url = raw_ret if (re.match(r"^(?:exp|exps|relay|cutvelo)://", raw_ret, re.I) or raw_ret == same_origin_app) else ""
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        callback = request.host_url.rstrip("/") + "/auth/google/callback"
        now_ts = time.time()
        with google_lock:
            for k in list(google_pending):
                if google_pending[k]["expires"] < now_ts:
                    google_pending.pop(k, None)
            google_pending[state] = {
                "verifier": verifier,
                "callback": callback,
                "return_url": return_url,
                "expires": now_ts + 600,
            }
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(
            {
                "client_id": client_id,
                "redirect_uri": callback,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "prompt": "select_account",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return jsonify(ok=True, url=url, callback=callback)

    @app.get("/auth/google/callback")
    def auth_google_callback():
        """Handle Google Sign-In OAuth callback, create/login CutVelo user, and return to app."""
        state = str(request.args.get("state") or "").strip()
        with google_lock:
            entry = google_pending.pop(state, None)
        return_url = entry["return_url"] if entry else ""
        if request.args.get("error"):
            return _google_redirect_out(return_url, {"error": str(request.args.get("error"))})
        code = str(request.args.get("code") or "").strip()
        if not entry or entry["expires"] < time.time() or not code:
            return _google_redirect_out(return_url, {"error": "Sign-in session expired. Please try again."})

        client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
        client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
        form = urllib.parse.urlencode(
            {
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": entry["callback"],
                "grant_type": "authorization_code",
                "code_verifier": entry["verifier"],
            }
        ).encode("utf-8")
        try:
            tok_req = urllib.request.Request(
                "https://oauth2.googleapis.com/token",
                data=form,
                headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "CutVelo/1.0"},
                method="POST",
            )
            with urllib.request.urlopen(tok_req, timeout=15) as resp:
                tok_data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            return _google_redirect_out(return_url, {"error": f"Google token exchange failed: {exc}"})

        verified = None
        if tok_data.get("id_token"):
            try:
                verified = _verify_google_id_token(tok_data["id_token"], client_id)
            except Exception:
                verified = None
        if not verified and tok_data.get("access_token"):
            try:
                ui_req = urllib.request.Request(
                    "https://openidconnect.googleapis.com/v1/userinfo",
                    headers={
                        "Authorization": "Bearer " + str(tok_data["access_token"]),
                        "User-Agent": "CutVelo/1.0",
                    },
                )
                with urllib.request.urlopen(ui_req, timeout=12) as resp:
                    ui = json.loads(resp.read().decode("utf-8"))
                sub = str(ui.get("sub") or "").strip()
                if sub:
                    verified = {
                        "sub": sub,
                        "email": str(ui.get("email") or "").strip().lower(),
                        "name": str(ui.get("name") or "").strip(),
                    }
            except Exception:
                verified = None

        if not verified:
            return _google_redirect_out(return_url, {"error": "Could not verify your Google account."})

        token, _user = _upsert_oauth_user(
            "google",
            verified["sub"],
            verified.get("email", ""),
            verified.get("name", ""),
        )
        return _google_redirect_out(return_url, {"token": token})
