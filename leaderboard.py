"""CutVelo Opt-In Creator Leaderboard with randomized handles & anti-email similarity protection."""
from __future__ import annotations

from datetime import datetime, timezone
import difflib
import json
import re
import secrets

from flask import jsonify, request

from publisher import list_platform_accounts

_HANDLE_RE = re.compile(r"^@[a-zA-Z0-9_.]{3,24}$")

_PREFIXES = (
    "Velo", "Apex", "Neon", "Pulse", "Nova", "Volt", "Turbo", "Hyper",
    "Prism", "Flux", "Nitro", "Echo", "Zephyr", "Viral", "Orbit", "Blaze",
    "Onyx", "Lunar", "Cyber", "Sonic", "Rapid", "Titan", "Zenith", "Alpha",
)
_SUFFIXES = (
    "Cut", "Clip", "Frame", "Reel", "Edit", "Loop", "Drop", "Shot",
    "Wave", "Flow", "Spark", "Drift", "Edge", "Core", "Shift", "Peak",
    "Vibe", "Reelz", "Studio", "Sync", "Flash", "Motion",
)

_LEET_MAP = str.maketrans("013457@$", "oieastas")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").strip().lower())


def _deleet(text: str) -> str:
    return re.sub(r"[^a-z]", "", str(text or "").strip().lower().translate(_LEET_MAP))


def check_email_similarity(handle: str, email: str) -> str | None:
    """Return an error string if `handle` is too similar to `email`, else None."""
    clean_email = str(email or "").strip().lower()
    if not clean_email or "@" not in clean_email:
        return None
    local_part = clean_email.split("@", 1)[0]
    raw_handle = str(handle or "").strip().lstrip("@").lower()

    norm_h = _normalize_alnum(raw_handle)
    norm_e = _normalize_alnum(local_part)
    leet_h = _deleet(raw_handle)
    leet_e = _deleet(local_part)

    err = "Username is too similar to your email address. Please make a new username."

    if not norm_h or not norm_e:
        return None

    # 1. Exact or substring match (length >= 3)
    if norm_h == norm_e:
        return err
    if len(norm_e) >= 3 and norm_e in norm_h:
        return err
    if len(norm_h) >= 3 and norm_h in norm_e:
        return err

    # 2. Leetspeak-decoded match (catches j0hn_d0e vs john.doe)
    if len(leet_e) >= 4 and len(leet_h) >= 4:
        if leet_e in leet_h or leet_h in leet_e:
            return err
        if difflib.SequenceMatcher(None, leet_h, leet_e).ratio() >= 0.58:
            return err

    # 3. Token-level check on email local part (splits on dots, underscores, hyphens, digits)
    _GENERIC_TOKENS = {"the", "and", "for", "you", "pro", "app", "web", "dev", "mail", "user", "info", "team"}
    tokens = [
        t for t in re.split(r"[^a-z]+", local_part)
        if len(t) >= 3 and t not in _GENERIC_TOKENS
    ]
    for tok in tokens:
        if tok in norm_h or tok in leet_h:
            return err

    # 4. Overall fuzzy similarity ratio
    if difflib.SequenceMatcher(None, norm_h, norm_e).ratio() >= 0.55:
        return err

    return None


def _generate_random_handle(db, avoid_email: str = "") -> str:
    for _ in range(50):
        cand = f"@{secrets.choice(_PREFIXES)}{secrets.choice(_SUFFIXES)}{secrets.randbelow(900) + 100}"
        if avoid_email and check_email_similarity(cand, avoid_email):
            continue
        exists = db.execute(
            "SELECT 1 FROM leaderboard_entries WHERE display_handle_lower = ?",
            (cand.lower(),),
        ).fetchone()
        if not exists:
            return cand
    return f"@Velo{secrets.token_hex(4)}"


def install_leaderboard(app, store, vault):
    """Register CutVelo Leaderboard SQLite table and REST endpoints."""
    with store.connect() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS leaderboard_entries (
                user_key TEXT PRIMARY KEY,
                display_handle TEXT NOT NULL UNIQUE,
                display_handle_lower TEXT NOT NULL UNIQUE,
                opted_in INTEGER NOT NULL DEFAULT 0,
                total_views INTEGER NOT NULL DEFAULT 0,
                total_likes INTEGER NOT NULL DEFAULT 0,
                total_comments INTEGER NOT NULL DEFAULT 0,
                total_posts INTEGER NOT NULL DEFAULT 0,
                youtube_views INTEGER NOT NULL DEFAULT 0,
                instagram_views INTEGER NOT NULL DEFAULT 0,
                tiktok_views INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        try:
            db.execute("ALTER TABLE leaderboard_entries ADD COLUMN tiktok_views INTEGER NOT NULL DEFAULT 0")
        except Exception:
            pass

    def _resolve_actor() -> tuple[str, str, str | None]:
        """Returns (user_key, email_for_similarity_check, user_id_or_none)."""
        ua = app.extensions.get("user_auth") or {}
        user = ua.get("resolve_current_user", lambda: None)()
        if user and user.get("id"):
            return f"u:{user['id']}", str(user.get("email") or ""), str(user["id"])
        return "owner", "", None

    def _compute_verified_metrics(user_id: str | None) -> dict:
        """Sum real verified analytics metrics across this user's connected YT, IG & TikTok accounts."""
        ua = app.extensions.get("user_auth") or {}
        owned_fn = ua.get("owned_account_ids")
        allowed_prefixes: list[str] = []
        for plat in ("youtube", "instagram"):
            if user_id and owned_fn:
                ids = owned_fn(plat, user_id)
            else:
                ids = {str(a.get("id") or "") for a in list_platform_accounts(vault, plat) if a.get("id")}
            for aid in ids:
                if aid:
                    allowed_prefixes.append(f"{plat}:{aid}:")
        # Include TikTok Display API analytics if connected for this user
        tk = vault.get("tiktok") or {}
        if tk.get("open_id"):
            tk_owner = str(tk.get("owner_user_id") or "")
            if not user_id or tk_owner == str(user_id):
                allowed_prefixes.append(f"tiktok:{tk['open_id']}:")

        yt_views = 0
        ig_views = 0
        tt_views = 0
        likes = 0
        comments = 0
        posts = 0
        if allowed_prefixes:
            try:
                with store.connect() as db:
                    rows = db.execute("SELECT id, body FROM analytics_snapshots").fetchall()
                for row in rows:
                    sid = str(row["id"] or "")
                    if not any(sid.startswith(p) for p in allowed_prefixes):
                        continue
                    try:
                        body = json.loads(row["body"] or "{}")
                    except Exception:
                        continue
                    m = body.get("metrics") or {}
                    if not isinstance(m, dict):
                        continue
                    posts += 1
                    v = int(m.get("views") or 0)
                    if sid.startswith("youtube:"):
                        yt_views += max(0, v)
                    elif sid.startswith("tiktok:"):
                        tt_views += max(0, v)
                    else:
                        ig_views += max(0, v)
                    likes += max(0, int(m.get("likes") or 0))
                    comments += max(0, int(m.get("comments") or 0))
            except Exception:
                pass
        return {
            "total_views": yt_views + ig_views + tt_views,
            "total_likes": likes,
            "total_comments": comments,
            "total_posts": posts,
            "youtube_views": yt_views,
            "instagram_views": ig_views,
            "tiktok_views": tt_views,
        }

    def _ensure_entry(db, user_key: str, email: str, user_id: str | None):
        row = db.execute("SELECT * FROM leaderboard_entries WHERE user_key = ?", (user_key,)).fetchone()
        if row:
            return dict(row)
        handle = _generate_random_handle(db, avoid_email=email)
        metrics = _compute_verified_metrics(user_id)
        now = _now_iso()
        db.execute(
            """
            INSERT OR IGNORE INTO leaderboard_entries
            (user_key, display_handle, display_handle_lower, opted_in, total_views, total_likes, total_comments, total_posts, youtube_views, instagram_views, tiktok_views, updated_at)
            VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_key,
                handle,
                handle.lower(),
                metrics["total_views"],
                metrics["total_likes"],
                metrics["total_comments"],
                metrics["total_posts"],
                metrics["youtube_views"],
                metrics["instagram_views"],
                metrics["tiktok_views"],
                now,
            ),
        )
        return dict(db.execute("SELECT * FROM leaderboard_entries WHERE user_key = ?", (user_key,)).fetchone())

    def _build_response(user_key: str, email: str, user_id: str | None, force_refresh: bool = False) -> dict:
        metrics = _compute_verified_metrics(user_id)
        now = _now_iso()
        refreshing = False
        if metrics["total_posts"] == 0 or force_refresh:
            try:
                ref = app.extensions.get("refresh_analytics")
                if ref:
                    triggered = ref()
                    refreshing = bool(triggered)
            except Exception:
                pass
        with store.connect() as db:
            me = _ensure_entry(db, user_key, email, user_id)
            # Keep current user's verified metrics fresh whenever snapshots are populated;
            # never wipe restored Drive views to 0 on cold boot before Analytics finishes syncing.
            has_live_snapshots = metrics["total_posts"] > 0
            if has_live_snapshots and (
                metrics["total_views"] != me["total_views"]
                or metrics["total_likes"] != me["total_likes"]
                or metrics["total_comments"] != me["total_comments"]
                or metrics["total_posts"] != me["total_posts"]
                or metrics["youtube_views"] != me["youtube_views"]
                or metrics["instagram_views"] != me["instagram_views"]
                or metrics["tiktok_views"] != int(me.get("tiktok_views") or 0)
            ):
                db.execute(
                    """
                    UPDATE leaderboard_entries
                    SET total_views = ?, total_likes = ?, total_comments = ?, total_posts = ?,
                        youtube_views = ?, instagram_views = ?, tiktok_views = ?, updated_at = ?
                    WHERE user_key = ?
                    """,
                    (
                        metrics["total_views"],
                        metrics["total_likes"],
                        metrics["total_comments"],
                        metrics["total_posts"],
                        metrics["youtube_views"],
                        metrics["instagram_views"],
                        metrics["tiktok_views"],
                        now,
                        user_key,
                    ),
                )
                me = dict(db.execute("SELECT * FROM leaderboard_entries WHERE user_key = ?", (user_key,)).fetchone())

            ranked_rows = db.execute(
                """
                SELECT user_key, display_handle, total_views, total_likes, total_comments,
                       total_posts, youtube_views, instagram_views, tiktok_views, updated_at
                FROM leaderboard_entries
                WHERE opted_in = 1
                ORDER BY total_views DESC, total_likes DESC, updated_at ASC
                LIMIT 1000
                """
            ).fetchall()
            total_opted_in = int(
                db.execute("SELECT COUNT(*) FROM leaderboard_entries WHERE opted_in = 1").fetchone()[0]
            )

        entries = []
        my_rank = None
        for idx, r in enumerate(ranked_rows, start=1):
            is_me = str(r["user_key"]) == user_key
            if is_me:
                my_rank = idx
            entries.append(
                {
                    "rank": idx,
                    "display_handle": r["display_handle"],
                    "total_views": int(r["total_views"] or 0),
                    "total_likes": int(r["total_likes"] or 0),
                    "total_comments": int(r["total_comments"] or 0),
                    "total_posts": int(r["total_posts"] or 0),
                    "youtube_views": int(r["youtube_views"] or 0),
                    "instagram_views": int(r["instagram_views"] or 0),
                    "tiktok_views": int(r["tiktok_views"] or 0),
                    "is_me": is_me,
                    "updated_at": r["updated_at"],
                }
            )

        return {
            "ok": True,
            "refreshing": refreshing,
            "me": {
                "display_handle": me["display_handle"],
                "opted_in": bool(me["opted_in"]),
                "rank": my_rank,
                "total_views": int(me["total_views"] or 0),
                "total_likes": int(me["total_likes"] or 0),
                "total_comments": int(me["total_comments"] or 0),
                "total_posts": int(me["total_posts"] or 0),
                "youtube_views": int(me["youtube_views"] or 0),
                "instagram_views": int(me["instagram_views"] or 0),
                "tiktok_views": int(me.get("tiktok_views") or 0),
                "updated_at": me["updated_at"],
            },
            "entries": entries,
            "total_opted_in": total_opted_in,
        }

    def _persist_leaderboard():
        ds = app.config.get("DRIVE_SYNC")
        if ds:
            try:
                ds.mark_state_dirty()
            except Exception:
                pass

    @app.get("/api/leaderboard")
    def get_leaderboard():
        user_key, email, user_id = _resolve_actor()
        force_refresh = str(request.args.get("refresh") or "").strip().lower() in ("1", "true", "yes")
        return jsonify(_build_response(user_key, email, user_id, force_refresh=force_refresh))

    @app.post("/api/leaderboard/profile")
    def update_leaderboard_profile():
        body = request.get_json(silent=True) or {}
        user_key, email, user_id = _resolve_actor()
        # Allow client to also pass email hint if in preview mode, preferring server-verified email
        check_email = email or str(body.get("email") or "").strip().lower()
        now = _now_iso()

        with store.connect() as db:
            me = _ensure_entry(db, user_key, check_email, user_id)
            new_handle = me["display_handle"]

            if body.get("randomize"):
                new_handle = _generate_random_handle(db, avoid_email=check_email)
            elif "display_handle" in body and body.get("display_handle") is not None:
                raw = str(body.get("display_handle") or "").strip()
                if raw and not raw.startswith("@"):
                    raw = "@" + raw
                if not _HANDLE_RE.match(raw):
                    return jsonify(
                        ok=False,
                        error="Username must be 3–24 characters (letters, numbers, dots, or underscores).",
                    ), 400
                sim_err = check_email_similarity(raw, check_email)
                if sim_err:
                    return jsonify(ok=False, error=sim_err), 400
                taken = db.execute(
                    "SELECT user_key FROM leaderboard_entries WHERE display_handle_lower = ?",
                    (raw.lower(),),
                ).fetchone()
                if taken and str(taken["user_key"]) != user_key:
                    return jsonify(ok=False, error=f"{raw} is already taken on the leaderboard. Pick another username."), 409
                new_handle = raw

            new_opted_in = int(bool(body["opted_in"])) if "opted_in" in body else int(me["opted_in"])
            metrics = _compute_verified_metrics(user_id)
            use_live = metrics["total_posts"] > 0
            db.execute(
                """
                UPDATE leaderboard_entries
                SET display_handle = ?, display_handle_lower = ?, opted_in = ?,
                    total_views = ?, total_likes = ?, total_comments = ?, total_posts = ?,
                    youtube_views = ?, instagram_views = ?, tiktok_views = ?, updated_at = ?
                WHERE user_key = ?
                """,
                (
                    new_handle,
                    new_handle.lower(),
                    new_opted_in,
                    metrics["total_views"] if use_live else me["total_views"],
                    metrics["total_likes"] if use_live else me["total_likes"],
                    metrics["total_comments"] if use_live else me["total_comments"],
                    metrics["total_posts"] if use_live else me["total_posts"],
                    metrics["youtube_views"] if use_live else me["youtube_views"],
                    metrics["instagram_views"] if use_live else me["instagram_views"],
                    metrics["tiktok_views"] if use_live else int(me.get("tiktok_views") or 0),
                    now,
                    user_key,
                ),
            )

        _persist_leaderboard()
        return jsonify(_build_response(user_key, check_email, user_id))
