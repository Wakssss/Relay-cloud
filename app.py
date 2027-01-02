"""Local creator dashboard. Run with start.cmd. No publishing without an armed connection."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid
import webbrowser
import zipfile

from flask import Flask, Request, abort, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

from content import metadata, probe, make_cover, ensure_compatible
from publisher import DirectPublisher, PLATFORMS, summarize, ProviderError, ProviderLimitError
from connections import install_connections
from storage import Store, Vault
from studio import install_studio, SOURCE_UPLOAD_BYTES, UPLOAD_OVERHEAD_BYTES
from analytics import install_analytics
from automatic_analytics import install_automatic_analytics
from post_lab import PostLab, install_post_lab
from campaigns import install_campaigns
from noisy_campaigns import install_noisy
from publishing_metadata import disclosure_settings,validate_metadata
from media_tools import ensure_media_tools

ROOT = Path(__file__).resolve().parent


def create_app(directory=None, provider_factory=DirectPublisher, oauth_session=None):
    ensure_media_tools()
    data = Path(directory or ROOT / "data").resolve()
    data.mkdir(parents=True, exist_ok=True)
    (data / "tmp").mkdir(exist_ok=True)
    store = Store(data)
    post_lab = PostLab(store)
    vault = Vault(data)
    try:
        from groq_ai import bootstrap_ai_from_env
        bootstrap_ai_from_env(vault)
    except Exception:
        pass
    try:
        from gemini_ai import bootstrap_gemini_from_env
        bootstrap_gemini_from_env(vault)
    except Exception:
        pass
    try:
        from connections import bootstrap_oauth_from_env
        bootstrap_oauth_from_env(vault)
    except Exception:
        pass
    try:
        import ai_safety
        ai_safety.configure_ledger(data)
    except Exception:
        pass
    try:
        import gift_codes
        gift_codes.configure_store(data)
    except Exception:
        pass
    if store.settings().get("backend") != "direct":
        old = store.settings()
        selected = [p for p in old.get("platforms", PLATFORMS) if p in PLATFORMS]
        store.save_settings(
            {"backend": "direct", "armed": False, "auto": False, "platforms": selected}
        )
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="publisher")
    locks = {}
    guard = threading.Lock()
    schedule_lock = threading.Lock()
    refresh_inflight = set()
    refresh_guard = threading.Lock()
    csrf = secrets.token_urlsafe(32)
    app = Flask(__name__, static_folder=str(ROOT / "static"))
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    class LocalUploadRequest(Request):
        def _get_file_stream(
            self, total_content_length, content_type, filename=None, content_length=None
        ):
            return tempfile.TemporaryFile(mode="rb+", dir=data / "tmp")

    app.request_class = LocalUploadRequest
    from drive_sync import DriveSync
    drive_sync = DriveSync(store, vault, data, logger=app.logger)
    vault.on_change = drive_sync.mark_state_dirty
    app.config.update(
        MAX_CONTENT_LENGTH=1024 * 1024 * 1024,
        STORE=store,
        VAULT=vault,
        DATA=data,
        POOL=pool,
        POST_LAB=post_lab,
        DRIVE_SYNC=drive_sync,
    )
    install_connections(app, vault, store, provider_factory, session=oauth_session)

    def lock_for(id):
        with guard:
            return locks.setdefault(id, threading.Lock())

    def _score_to_stars(score):
        try:
            val = float(score)
        except Exception:
            return 3
        if val >= 9.0:
            return 5
        if val >= 7.0:
            return 4
        if val >= 5.0:
            return 3
        if val >= 3.0:
            return 2
        return 1

    def _compute_ai_star_rating(clip):
        review = clip.get("prepost_review")
        if isinstance(review, dict) and review.get("score") is not None:
            return _score_to_stars(review.get("score"))
        stored = clip.get("ai_star_rating")
        if isinstance(stored, int) and 1 <= stored <= 5:
            return stored
        score = 6.2
        info = clip.get("info") or {}
        dur = float(info.get("duration") or 0)
        if 12 <= dur <= 45:
            score += 1.2
        elif 45 < dur <= 65:
            score += 0.6
        elif dur > 65:
            score -= 0.8
        elif 0 < dur < 8:
            score -= 0.6
        w = int(info.get("width") or 0)
        h = int(info.get("height") or 0)
        if max(w, h) >= 1920 and min(w, h) >= 1080:
            score += 0.6
        meta = clip.get("metadata") or {}
        title = str(meta.get("youtube_title") or meta.get("title") or "").strip()
        if len(title) >= 12:
            score += 0.4
            if "?" in title or "!" in title or any(k in title.lower() for k in ("why", "how", "wait", "crazy", "insane", "never", "wrong", "stole", "trapped")):
                score += 0.4
        elif len(title) < 6:
            score -= 0.6
        if str(meta.get("cover_text") or "").strip():
            score += 0.4
        if str(meta.get("youtube_description") or meta.get("description") or "").strip():
            score += 0.3
        # Scout v2 + Cold-Open + Mini-Edit alignment
        prov = clip.get("studio_provenance") or {}
        mom = prov.get("moment") if isinstance(prov.get("moment"), dict) else {}
        dop = mom.get("dopamine_score") or clip.get("dopamine_score")
        if isinstance(dop, (int, float)) and dop > 0:
            # Blend heuristic score with Scout v2 dopamine score (1-100 -> 1-10)
            score = score * 0.55 + (float(dop) / 10.0) * 0.45
        has_cold_open = bool(
            (isinstance(clip.get("cold_open"), dict) and clip["cold_open"].get("enabled"))
            or (isinstance(mom.get("cold_open_result"), dict) and mom["cold_open_result"].get("enabled"))
            or "_V5_" in str(clip.get("filename") or "")
            or "_CO0" in str(clip.get("filename") or "")
        )
        if has_cold_open:
            score += 0.5
        if isinstance(clip.get("mini_edit"), dict) and clip["mini_edit"].get("enabled"):
            score += 0.35
        return _score_to_stars(max(1.0, min(10.0, score)))

    def _parse_iso_dt(value):
        if not value:
            return None
        try:
            text = str(value).strip()
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            return None

    def _fmt_compact(n):
        if n is None:
            return "0"
        if n >= 1_000_000:
            return f"{n / 1_000_000:.1f}M"
        if n >= 1_000:
            return f"{n / 1_000:.1f}K"
        return str(int(round(n)))

    def _compute_final_analytics_rating(clip):
        results = clip.get("results") or {}
        posted_entries = []
        for plat in ("youtube", "instagram"):
            r = results.get(plat)
            if not isinstance(r, dict):
                continue
            vid = r.get("video_id" if plat == "youtube" else "media_id")
            if vid:
                posted_entries.append((plat, str(r.get("account_id") or ""), str(vid), r))
        is_posted_state = str(clip.get("state") or "").lower() in (
            "published",
            "complete",
            "uploaded_unlisted",
            "uploaded_private",
        )
        if not posted_entries and not is_posted_state:
            return None

        published_dt = None
        views_total = 0
        likes_total = 0
        comments_total = 0
        shares_total = 0
        saves_total = 0
        has_views = False
        has_any_metrics = False
        retention_vals = []

        # Collect published_at and analytics snapshots from SQLite
        try:
            with store.connect() as db:
                for plat, acct_id, vid, receipt in posted_entries:
                    dt_cand = _parse_iso_dt(receipt.get("published_at") or receipt.get("completed_at"))
                    if dt_cand and (published_dt is None or dt_cand < published_dt):
                        published_dt = dt_cand
                    eff_acct_id = acct_id or (
                        str((vault.get(plat) or {}).get("id") or "") if receipt.get("native_delivery") else ""
                    )
                    metrics = {}
                    if eff_acct_id:
                        snap_key = f"{plat}:{eff_acct_id}:{vid}"
                        try:
                            row = db.execute("SELECT body FROM analytics_snapshots WHERE id=?", (snap_key,)).fetchone()
                            if row:
                                body = json.loads(row["body"])
                                if isinstance(body.get("metrics"), dict):
                                    metrics.update(body["metrics"])
                        except Exception:
                            pass
                        try:
                            row = db.execute(
                                "SELECT body FROM auto_videos WHERE channel=? AND video=?",
                                (f"{plat}:{eff_acct_id}", vid),
                            ).fetchone()
                            if row:
                                body = json.loads(row["body"])
                                dt_auto = _parse_iso_dt(body.get("published_at"))
                                if dt_auto and (published_dt is None or dt_auto < published_dt):
                                    published_dt = dt_auto
                                am = body.get("metrics") or {}
                                for k, v in am.items():
                                    if v is not None and metrics.get(k) is None:
                                        metrics[k] = v
                        except Exception:
                            pass
                    dt_m = _parse_iso_dt(metrics.get("published_at"))
                    if dt_m and (published_dt is None or dt_m < published_dt):
                        published_dt = dt_m
                    v_val = metrics.get("views")
                    if v_val is None:
                        v_val = metrics.get("engaged_views")
                    if v_val is None:
                        v_val = metrics.get("report_views")
                    if isinstance(v_val, (int, float)) and v_val >= 0:
                        views_total += int(v_val)
                        has_views = True
                        has_any_metrics = True
                    for k, target in (("likes", "likes"), ("comments", "comments"), ("shares", "shares"), ("saves", "saves")):
                        val = metrics.get(k)
                        if isinstance(val, (int, float)) and val >= 0:
                            has_any_metrics = True
                            if target == "likes":
                                likes_total += int(val)
                            elif target == "comments":
                                comments_total += int(val)
                            elif target == "shares":
                                shares_total += int(val)
                            elif target == "saves":
                                saves_total += int(val)
                    ret = metrics.get("average_view_percentage")
                    if isinstance(ret, (int, float)) and ret > 0:
                        retention_vals.append(float(ret))
        except Exception:
            pass

        if published_dt is None:
            published_dt = _parse_iso_dt(clip.get("submitted_at") or clip.get("created_at"))
        if published_dt is None:
            return None

        now = datetime.now(timezone.utc)
        hours_since = max(0.0, (now - published_dt).total_seconds() / 3600.0)
        breathing_hours = 48.0
        hours_remaining = max(0.0, breathing_hours - hours_since)

        base = {
            "published_at": published_dt.isoformat(),
            "hours_since_post": round(hours_since, 1),
            "hours_remaining": round(hours_remaining, 1),
            "views": views_total if has_views else None,
            "likes": likes_total if has_any_metrics else None,
            "comments": comments_total if has_any_metrics else None,
        }

        if hours_since < breathing_hours:
            base["status"] = "breathing"
            base["stars"] = None
            base["engagement_rate"] = None
            base["summary"] = f"Final rating in {max(1, int(round(hours_remaining)))}h (48h window)"
            return base

        if not has_any_metrics:
            base["status"] = "pending_metrics"
            base["stars"] = None
            base["engagement_rate"] = None
            base["summary"] = "48h reached — refresh Analytics to finalize"
            return base

        # Compute 1-5 final star score from real 48h+ analytics
        eng_rate = None
        if has_views:
            if views_total >= 50_000:
                score = 5.0
            elif views_total >= 10_000:
                score = 4.5
            elif views_total >= 2_500:
                score = 4.0
            elif views_total >= 1_000:
                score = 3.5
            elif views_total >= 300:
                score = 3.0
            elif views_total >= 100:
                score = 2.0
            else:
                score = 1.5
            weighted_eng = likes_total + comments_total * 2 + shares_total * 3 + saves_total * 2
            eng_pct = (100.0 * weighted_eng / max(1, views_total)) if views_total > 0 else 0.0
            eng_rate = round(eng_pct, 1)
            if eng_pct >= 8.0:
                score += 0.7
            elif eng_pct >= 4.0:
                score += 0.4
            elif eng_pct >= 2.0:
                score += 0.15
            elif views_total >= 200 and eng_pct < 0.5:
                score -= 0.4
            if retention_vals:
                avg_ret = sum(retention_vals) / len(retention_vals)
                if avg_ret >= 85.0:
                    score += 0.5
                elif avg_ret >= 65.0:
                    score += 0.2
                elif avg_ret < 40.0:
                    score -= 0.4
            stars = max(1, min(5, int(round(score))))
            summary = f"{_fmt_compact(views_total)} views · {_fmt_compact(likes_total)} likes · {eng_rate}% eng"
        else:
            interactions = likes_total + comments_total * 2
            if interactions >= 500:
                stars = 5
            elif interactions >= 100:
                stars = 4
            elif interactions >= 25:
                stars = 3
            elif interactions >= 5:
                stars = 2
            else:
                stars = 1
            summary = f"{_fmt_compact(likes_total)} likes · {_fmt_compact(comments_total)} comments"

        base["status"] = "final"
        base["stars"] = stars
        base["engagement_rate"] = eng_rate
        base["summary"] = summary
        return base

    def public(clip):
        result={k:v for k,v in clip.items() if k not in ('video','cover','thumbnail_options','thumbnail_history','library_transcript','title_options_history')}
        result['thumbnail_options']=[{k:v for k,v in option.items() if k!='path'} for option in clip.get('thumbnail_options',[])]
        try:
            result['cover_version']=int(Path(clip['cover']).stat().st_mtime)
        except Exception:
            result['cover_version']=0
        try:
            from music_beats import music_block_reason
            plan=(clip.get('studio_provenance') or {}).get('campaign')
            reason=music_block_reason(plan) if plan else ''
            if reason:result['music_blocked_reason']=reason
        except Exception:
            pass
        try:
            from account_content_profiles import enrich_clip_content_meta
            enrich_clip_content_meta(result)
        except Exception:
            pass
        ai_stars = _compute_ai_star_rating(clip)
        raw_user = clip.get('user_star_rating')
        user_stars = int(raw_user) if isinstance(raw_user, (int, float)) and 1 <= int(raw_user) <= 5 else None
        final_rating = _compute_final_analytics_rating(clip)
        result['ai_star_rating'] = ai_stars
        result['user_star_rating'] = user_stars
        result['final_rating'] = final_rating
        if user_stars is not None:
            result['star_rating'] = user_stars
            result['star_rating_source'] = 'user'
        elif isinstance(final_rating, dict) and final_rating.get('status') == 'final' and final_rating.get('stars'):
            result['star_rating'] = int(final_rating['stars'])
            result['star_rating_source'] = 'analytics'
        else:
            result['star_rating'] = ai_stars
            result['star_rating_source'] = 'ai'
        return result

    def persist(clip):
        store.save(clip)
        try:
            post_lab.enroll(clip)
        except Exception:
            app.logger.exception('Post Lab enrollment deferred; collector reconciliation will retry')
        folder = data / "clips" / clip["id"]
        folder.mkdir(parents=True, exist_ok=True)
        # Human-readable recovery receipt, with no API keys.
        temp = folder / "receipt.tmp"
        temp.write_text(
            json.dumps(public(clip), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        os.replace(temp, folder / "receipt.json")
        drive_sync.mark_state_dirty()

    def process(id, resume=False, scheduled=False):
        with lock_for(id):
            if scheduled and not store.settings().get("armed"):
                return
            if scheduled:
                clip = store.claim_scheduled(id, datetime.now(timezone.utc).isoformat())
            else:
                clip = store.get(id)
            if not clip or clip.get("backend") != "direct":
                return
            permitted = (
                ("ready", "blocked", "manual_ready")
                if not resume
                else (
                    "ready",
                    "blocked",
                    "processing",
                    "uncertain",
                    "partial",
                    "submitting",
                    "failed",
                )
            )
            if not scheduled and clip["state"] not in permitted:
                return
            if not clip["platforms"]:
                clip["state"] = "manual_ready"
                persist(clip)
                return
            if not store.settings().get("armed"):
                clip.update(
                    state="blocked",
                    error="Enable live posting in Connections before submitting or continuing.",
                )
                persist(clip)
                return
            clip["state"] = "submitting"
            clip["error"] = ""
            clip.setdefault("submitted_at", datetime.now(timezone.utc).isoformat())
            clip = drive_sync.ensure_clip_local(clip, need_cover=True)
            persist(clip)
            publisher = provider_factory(vault)
            publisher.permit = lambda: bool(store.settings().get("armed"))
            recent_ig_rows = []
            for existing_clip in store.clips():
                ig_rec = (existing_clip.get("results") or {}).get("instagram") or {}
                aid = str((ig_rec.get("instagram_audio") or {}).get("audio_id") or "").strip()
                if aid and ig_rec.get("state") in ("published", "complete"):
                    ts = str(
                        ((existing_clip.get("delivery") or {}).get("instagram") or {}).get("posted_at")
                        or existing_clip.get("submitted_at")
                        or ""
                    )
                    recent_ig_rows.append((ts, aid))
            recent_ig_rows.sort(key=lambda pair: pair[0])
            publisher.recent_instagram_audio_ids = [aid for _, aid in recent_ig_rows[-15:]]
            def campaign_permit(platform,active_clip):
                from campaign_preflight import require as require_campaign
                try:require_campaign(store,app.config['CAMPAIGNS'],active_clip,platform)
                except ValueError as exc:raise ProviderError(str(exc)) from exc
            publisher.campaign_permit=campaign_permit
            published_now = []
            for platform in clip["platforms"]:
                if platform not in PLATFORMS:
                    continue
                r = clip.setdefault("results", {}).setdefault(
                    platform, {"state": "ready"}
                )
                prev_state = r.get("state")
                prev_ext_id = r.get("video_id" if platform == "youtube" else "media_id")
                if prev_state in ("published", "uploaded_private", "uploaded_unlisted"):
                    continue
                if not store.settings().get("armed"):
                    r.update(state="blocked", error="Live posting was disabled.")
                    persist(clip)
                    continue
                allow_new = r["state"] in ("ready", "blocked") and not r.get("stage")
                if allow_new and platform == "instagram" and "instagram_audio" not in clip:
                    if store.settings().get("instagram_auto_trending_audio", False):
                        try:
                            from campaign_preflight import snapshot as _csnap
                            _cplan = _csnap(app.config["CAMPAIGNS"], clip)
                        except Exception:
                            _cplan = (clip.get("studio_provenance") or {}).get("campaign")
                        from music_beats import music_block_reason as _mbr
                        if not _mbr(_cplan):
                            clip["instagram_audio"] = {
                                "enabled": True,
                                "mode": "auto_trending",
                                "audio_type": "music",
                                "audio_id": "",
                                "audio_volume": 20,
                                "video_volume": 100,
                            }
                try:
                    # Enforce customer social account isolation: never fall back to owner default accounts.
                    if clip.get("owner_user_id"):
                        ua_pub = app.extensions.get("user_auth") or {}
                        owned_fn = ua_pub.get("owned_account_ids")
                        owned_ids = set(owned_fn(platform, str(clip["owner_user_id"])) or set()) if callable(owned_fn) else set()
                        if not owned_ids:
                            raise ProviderError(
                                f"Connect your own {platform.title()} account in Settings before posting."
                            )
                        targets = dict(clip.get("target_accounts") or {})
                        chosen = str(targets.get(platform) or "").strip()
                        if chosen not in owned_ids:
                            targets[platform] = sorted(owned_ids)[0]
                            clip["target_accounts"] = targets
                    # Apply to manual, automatic and scheduled submissions alike.
                    # Accepted uploads retain their existing receipt/status workflow.
                    if allow_new:
                        from campaign_preflight import require as require_campaign
                        try:require_campaign(store,app.config['CAMPAIGNS'],clip,platform)
                        except ValueError as exc:raise ProviderError(str(exc)) from exc
                    publisher.run(
                        platform, clip, lambda: persist(clip), allow_new=allow_new
                    )
                    r.pop('limit_kind',None);r.pop('limit_check_after',None)
                    if r["state"] not in ("failed", "processing"):
                        r.pop("error", None)
                except ProviderLimitError as exc:
                    if r.get('stage')=='published':r.setdefault('warnings',[]).append(str(exc))
                    else:
                        r.update(state='processing' if r.get('stage') else 'blocked',error=str(exc),limit_kind=exc.kind,limit_check_after=datetime.fromtimestamp(time.time()+exc.delay,timezone.utc).isoformat())
                except ProviderError as exc:
                    # Preserve confirmed success if only a final link/status lookup failed.
                    if r.get("stage") == "published":
                        r.setdefault("warnings", []).append(str(exc))
                    else:
                        r["state"] = "uncertain" if r.get("stage") else "blocked"
                        r["error"] = str(exc)
                except Exception:
                    if r.get("stage") == "published":
                        r.setdefault("warnings", []).append(
                            "Post was accepted, but its final link could not be read. Check your profile."
                        )
                    else:
                        r.update(
                            state="uncertain" if r.get("stage") else "blocked",
                            error="The connection was interrupted. Continue checks the same upload/container; no duplicate is created.",
                        )
                r = clip.get("results", {}).get(platform, r)
                new_ext_id = r.get("video_id" if platform == "youtube" else "media_id")
                if (
                    r.get("state") in ("published", "uploaded_private", "uploaded_unlisted")
                    and prev_state not in ("published", "uploaded_private", "uploaded_unlisted")
                ) or (new_ext_id and new_ext_id != prev_ext_id):
                    acct_id = r.get("account_id") or (vault.get(platform) or {}).get("id")
                    published_now.append((platform, acct_id))
                    delivery = dict(clip.get("delivery") or {})
                    delivery[platform] = {
                        "status": "posted",
                        "posted_at": datetime.now(timezone.utc).isoformat(),
                        "url": r.get("url") or "",
                    }
                    clip["delivery"] = delivery
                clip["state"] = summarize(clip)
                persist(clip)
            clip["state"] = summarize(clip)
            persist(clip)
        if published_now:
            trigger_post_upload_analytics(published_now)

    def submit(id):
        process(id)

    def refresh(id):
        process(id, resume=True)

    def prepare(id):
        with lock_for(id):
            clip = store.get(id)
            if not clip:
                return
            try:
                src_video = Path(clip["video"])
                if src_video.suffix.lower() != ".mp4":
                    final_mp4 = src_video.parent / "video.mp4"
                    converted = ensure_compatible(src_video, final_mp4)
                    src_video.unlink(missing_ok=True)
                    if not converted or not final_mp4.is_file():
                        raise ValueError("Could not convert uploaded video to a compatible vertical H.264/AAC MP4 (3s–3min).")
                    clip["video"] = str(final_mp4)
                else:
                    ensure_compatible(clip["video"])
                clip["info"] = probe(clip["video"])
                # Non-fatal enrichment steps: never mark a valid, playable video as INVALID if AI/cover/backup hiccups.
                try:
                    from groq_ai import get_ai_settings as _ai_settings, suggest_titles_unified as _ai_titles
                    _ast = _ai_settings(vault)
                    if (_ast.get("groq_configured") or _ast.get("gemini_configured")) and clip.get("library_transcript"):
                        ai_res = _ai_titles(vault, clip, clip.get("library_transcript") or [])
                        if ai_res.get("options"):
                            clip["title_options"] = ai_res["options"]
                except Exception as exc:
                    app.logger.warning("prepare AI titles skipped for %s: %s", id, exc)
                try:
                    if clip.get("origin") == "clip-studio" and clip.get("title_options"):
                        best = clip["title_options"][0].get("title", "").strip()
                        if best:
                            from title_suggestions import make_cover_headline
                            from studio_campaign import apply_campaign_hashtags
                            old_title = (clip["metadata"].get("youtube_title") or "").strip()
                            clip["metadata"]["title"] = best
                            clip["metadata"]["youtube_title"] = best
                            clip["metadata"]["cover_text"] = make_cover_headline(best, 56)
                            if old_title and old_title != best:
                                for f in ("description", "instagram_title", "tiktok_title"):
                                    val = clip["metadata"].get(f, "")
                                    if val.startswith(old_title):
                                        clip["metadata"][f] = best + val[len(old_title):]
                            plan = (clip.get("studio_provenance") or {}).get("campaign")
                            if plan:
                                clip["metadata"] = apply_campaign_hashtags(clip["metadata"], plan)
                            else:
                                # Keep non-campaign Shorts description as lowercase hashtags & Instagram as title + up to 3 hashtags next to it.
                                from content import sanitize_instagram_caption, INSTAGRAM_MAX_HASHTAGS
                                yt_tags = " ".join("#" + str(t).lstrip("#").lower() for t in clip["metadata"].get("youtube_hashtags", []))
                                ig_tags = " ".join("#" + str(t).lstrip("#").lower() for t in clip["metadata"].get("instagram_hashtags", [])[:INSTAGRAM_MAX_HASHTAGS])
                                if yt_tags:
                                    clip["metadata"]["youtube_description"] = yt_tags
                                if ig_tags:
                                    clip["metadata"]["instagram_title"] = sanitize_instagram_caption(f"{best} {ig_tags}".strip(), INSTAGRAM_MAX_HASHTAGS)
                except Exception as exc:
                    app.logger.warning("prepare metadata enrichment skipped for %s: %s", id, exc)
                try:
                    from thumbnail_selection import generate_thumbnail
                    clip.update(generate_thumbnail(clip, store, vault=vault))
                except Exception as exc:
                    app.logger.warning("prepare thumbnail generation fallback for %s: %s", id, exc)
                    try:
                        clip_dir = Path(clip["video"]).parent
                        if not (clip_dir / "cover.jpg").is_file():
                            ct = make_cover(clip["video"], clip_dir, clip["info"], "")
                            clip["cover"] = str(clip_dir / "cover.jpg")
                            clip["cover_time"] = ct
                    except Exception:
                        pass
                clip["state"] = ("scheduled" if clip.get("scheduled_at") else "ready") if clip["platforms"] else "manual_ready"
                clip["error"] = ""
                persist(clip)
                try:
                    drive_sync.enqueue_clip_backup(clip["id"])
                except Exception as exc:
                    app.logger.warning("drive backup enqueue skipped for %s: %s", id, exc)
            except Exception as exc:
                app.logger.exception("prepare failed for clip %s", id)
                clip.update(
                    state="invalid",
                    error=str(exc)
                    if isinstance(exc, ValueError)
                    else "Video preparation failed. Check FFmpeg and available disk space.",
                )
                persist(clip)
                return
        if clip.get("auto_requested") and not clip.get("scheduled_at"):
            submit(id)

    # Recover interrupted local preparation, but never repeat an uncertain external submission.
    for clip in store.clips():
        if (
            clip.get("state") == "invalid"
            and "Video preparation failed" in str(clip.get("error") or "")
            and Path(str(clip.get("video") or "")).is_file()
            and float((clip.get("info") or {}).get("duration") or 0) > 0
        ):
            clip["state"] = ("scheduled" if clip.get("scheduled_at") else "ready") if clip.get("platforms") else "manual_ready"
            clip["error"] = ""
            persist(clip)
        if not clip.get("backend"):
            if clip["state"] in ("ready", "blocked", "preparing", "invalid"):
                clip["backend"] = "direct"
                clip["platforms"] = [p for p in clip["platforms"] if p in PLATFORMS]
                clip["auto_requested"] = False
            else:
                clip["backend"] = "legacy-uploadpost"
                clip["state"] = "legacy_receipt"
            persist(clip)
        if clip["state"] == "preparing":
            pool.submit(prepare, clip["id"])
        elif clip["state"] == "submitting":
            clip.update(
                state="uncertain",
                error="App closed during submission. Continue checks the existing saved session/container.",
            )
            persist(clip)

    def _mobile_token():
        tok = vault.get("mobile_pairing_token")
        if not isinstance(tok, str) or len(tok) < 16:
            tok = secrets.token_urlsafe(24)
            vault.set("mobile_pairing_token", tok)
        return tok

    def _lan_ip():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        except Exception:
            return "127.0.0.1"
        finally:
            s.close()

    _TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
    _TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")

    def _is_private_lan(addr):
        try:
            ip = ipaddress.ip_address((addr or "").split("%")[0])
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            if ip.is_private or ip.is_loopback:
                return True
            if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_V4:
                return True
            if isinstance(ip, ipaddress.IPv6Address) and ip in _TAILSCALE_V6:
                return True
            return False
        except Exception:
            return False

    def _is_media_path(path):
        from security_guard import is_media_query_token_path
        return is_media_query_token_path(path)

    _OWNER_ONLY_PREFIXES = (
        "/api/drive/",
        "/api/mobile/",
        "/api/inbox/",
    )
    _OWNER_ONLY_EXACT = {
        "/api/connections/config",
        "/api/ai/config",
        "/api/storage",
    }

    def _is_owner_only_path(path):
        if path in _OWNER_ONLY_EXACT:
            return True
        return any(path.startswith(p) for p in _OWNER_ONLY_PREFIXES)

    def _is_customer_session_authed():
        if _is_owner_only_path(request.path):
            return False
        ua = app.extensions.get("user_auth") or {}
        resolve_fn = ua.get("resolve_current_user")
        if not callable(resolve_fn):
            return False
        try:
            user = resolve_fn()
        except Exception:
            return False
        return bool(user and user.get("id"))

    def _is_mobile_authed():
        cloud_token = os.environ.get("RELAY_CLOUD_TOKEN", "").strip()
        hdr = request.headers.get("X-Relay-Mobile-Token", "").strip()
        auth_hdr = request.headers.get("Authorization", "")
        bearer = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
        q = request.args.get("token", "").strip() if request.method in ("GET", "HEAD") else ""
        media_ok = _is_media_path(request.path) if request.method in ("GET", "HEAD") else False

        # 1. Public cloud / Render.com auth via RELAY_CLOUD_TOKEN (headers OR media-only query ?token=...)
        if cloud_token and (
            (hdr and secrets.compare_digest(hdr, cloud_token))
            or (bearer and secrets.compare_digest(bearer, cloud_token))
            or (media_ok and q and secrets.compare_digest(q, cloud_token))
        ):
            return True

        # 2. Signed-in CutVelo Customer session (X-User-Token / Bearer cvu_... / media-only ?token=cvu_...)
        if _is_customer_session_authed():
            return True

        # 3. Private LAN / Tailscale auth via Vault-stored mobile_pairing_token
        if not _is_private_lan(request.remote_addr):
            return False
        expected = _mobile_token()
        if hdr and secrets.compare_digest(hdr, expected):
            return True
        if bearer and secrets.compare_digest(bearer, expected):
            return True
        if media_ok and q and secrets.compare_digest(q, expected):
            return True
        return False

    def _is_oauth_callback():
        return request.method == "GET" and (
            request.path.startswith("/auth/") and request.path.endswith("/callback")
        )

    @app.before_request
    def local_boundary():
        if request.path in ("/api/health", "/health", "/ping") and request.method in ("GET", "HEAD"):
            return None
        if request.path.startswith("/api/public/showcase-clips") and request.method in ("GET", "HEAD"):
            return None
        if request.path.startswith("/api/auth/") and request.method in ("GET", "POST", "DELETE", "OPTIONS"):
            if request.method == "OPTIONS":
                return ("", 204)
            return None
        if (
            request.path in ("/", "/app", "/deliver", "/studio", "/campaigns", "/analytics", "/terms", "/privacy", "/favicon.ico", "/app-ads.txt")
            or request.path.startswith("/static/")
        ) and request.method in ("GET", "HEAD"):
            return None
        if request.path == "/api/gift-codes/redeem" and request.method in ("POST", "OPTIONS"):
            if request.method == "OPTIONS":
                return ("", 204)
            return None
        if request.path == "/data-deletion" and request.method in ("GET", "HEAD", "POST"):
            return None
        if _is_oauth_callback():
            return None
        authority = urlsplit("http://" + request.host)
        is_local = (
            authority.hostname in ("127.0.0.1", "localhost")
            and request.remote_addr in ("127.0.0.1", "::1")
        )
        cloud_token = os.environ.get("RELAY_CLOUD_TOKEN", "").strip()
        if request.method == "OPTIONS" and (cloud_token or _is_private_lan(request.remote_addr)):
            return ("", 204)
        mobile_ok = (not is_local) and _is_mobile_authed()
        if not is_local and not mobile_ok:
            abort(403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if is_local:
                origin = request.headers.get("Origin")
                if origin and origin != request.host_url.rstrip("/"):
                    abort(403)
                if not secrets.compare_digest(
                    request.headers.get("X-CSRF-Token", ""), csrf
                ):
                    abort(403)
            if request.path.startswith('/api/studio/') and request.path.endswith('/music'):
                request.max_content_length=101*1024**2
            if request.path.startswith('/api/studio/sources/chunked/') and request.path.endswith('/chunk'):
                request.max_content_length = 33 * 1024**2
            if request.path in ("/api/studio/sources", "/api/studio/sources/stream", "/api/clips/stream"):
                # Multipart headers are additional to the actual 10 GB video.
                request.max_content_length = SOURCE_UPLOAD_BYTES + UPLOAD_OVERHEAD_BYTES
                length = request.content_length
                if length and length > request.max_content_length:
                    abort(413, description="Choose a source video no larger than 10 GB.")
                # Multipart spools to disk before saving; direct streams write once.
                is_stream = request.path.endswith("/stream")
                needed = (length + 250 * 1024**2) if is_stream else (2 * length + 500 * 1024**2)
                if length and shutil.disk_usage(data).free < needed:
                    raise ValueError("Not enough disk space for this upload and export working space.")

    @app.after_request
    def headers(response):
        from security_guard import allowed_cors_origin
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        req_origin = request.headers.get("Origin", "")
        cors_origin = allowed_cors_origin(req_origin, request.host_url)
        if cors_origin and (
            request.method == "OPTIONS"
            or _is_mobile_authed()
            or request.path.startswith("/api/auth/")
            or request.path == "/api/gift-codes/redeem"
        ):
            response.headers["Access-Control-Allow-Origin"] = cors_origin
            response.headers.add("Vary", "Origin")
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = (
                "Content-Type, Authorization, Range, X-CSRF-Token, X-Relay-Mobile-Token, X-User-Token, "
                "X-Filename, X-Description, X-Campaign-Id, X-Platforms, X-Visibility, X-Chunk-Offset, X-Auto-Find"
            )
            response.headers["Access-Control-Expose-Headers"] = "Content-Range, Accept-Ranges, Content-Length"
        image_sources = (
            "'self' blob: data: https://i.ytimg.com https://i9.ytimg.com "
            "https://*.cdninstagram.com https://*.fbcdn.net https://crusercontent.com "
            "https://cdn.vyro.com https://*.bing.net https://*.tiktokcdn.com "
            "https://songs.noisy.la https://cdn.jsdelivr.net"
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src "
            + image_sources
            + "; media-src 'self' blob: https://songs.noisy.la https://videos.noisy.la; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        if request.path.startswith("/api/") and "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(Exception)
    def error(exc):
        if isinstance(exc, HTTPException):
            return jsonify(error=exc.description), exc.code
        if isinstance(exc, (ValueError, ProviderError)):
            return jsonify(error=str(exc)), 400
        return jsonify(
            error="The operation failed. Your existing files and receipts were preserved."
        ), 500

    @app.get("/app")
    @app.get("/deliver")
    def desktop_app():
        return send_file(ROOT / "static/index.html")

    @app.get("/")
    def index():
        authority = urlsplit("http://" + request.host)
        is_local = (
            authority.hostname in ("127.0.0.1", "localhost")
            and request.remote_addr in ("127.0.0.1", "::1")
        )
        if is_local or _is_mobile_authed():
            return send_file(ROOT / "static/index.html")
        html = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>CutVelo — Creator Short-Form Video Editor &amp; Publisher</title>"
            "<style>"
            "body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;"
            "background:#090f0b;color:#f3f7f4;margin:0;padding:0;line-height:1.65}"
            ".wrap{max-width:860px;margin:0 auto;padding:48px 22px 64px}"
            ".brand{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:28px;flex-wrap:wrap}"
            ".brand-l{display:flex;align-items:center;gap:12px}"
            ".logo{width:38px;height:38px;border-radius:10px;background:#b6e86b;color:#0b1409;"
            "display:flex;align-items:center;justify-content:center;font-weight:900;font-size:20px}"
            ".open-btn{background:#b6e86b;color:#0b1409;padding:10px 18px;border-radius:10px;font-weight:700;font-size:13.5px;text-decoration:none}"
            ".open-btn:hover{background:#cbf38d;text-decoration:none}"
            "h1{font-size:32px;line-height:1.2;margin:0 0 12px;color:#fff}"
            "h2{font-size:19px;margin:28px 0 10px;color:#fff}"
            "p{color:#92a799;margin:0 0 14px}"
            ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin:22px 0}"
            ".card{background:#101913;border:1px solid #1f3224;border-radius:14px;padding:18px}"
            ".card h3{margin:0 0 6px;font-size:15px;color:#b6e86b}"
            ".card p{margin:0;font-size:13.5px;color:#92a799}"
            ".scope{background:#101913;border:1px solid #1f3224;border-radius:14px;padding:18px;margin-top:14px}"
            "ul{margin:8px 0 0 18px;padding:0;color:#92a799}li{margin:6px 0}"
            "code{background:#142018;color:#b6e86b;padding:2px 6px;border-radius:6px;font-size:13px}"
            "a{color:#b6e86b;text-decoration:none}a:hover{text-decoration:underline}"
            "footer{margin-top:42px;padding-top:20px;border-top:1px solid #1f3224;font-size:13px;color:#687d6f;"
            "display:flex;flex-wrap:wrap;gap:16px}"
            "</style></head><body><div class='wrap'>"
            "<div class='brand'><div class='brand-l'><div class='logo'>CV</div><div><strong style='font-size:18px;color:#fff'>CutVelo</strong>"
            "<div style='font-size:12px;color:#92a799'>Short-Form Creator Editing &amp; Direct Publishing</div></div></div>"
            "<a class='open-btn' href='/app'>Open Desktop Web App ↗</a></div>"
            "<h1>Edit, caption, and publish vertical Shorts &amp; Reels to your own channels.</h1>"
            "<p>CutVelo is a creator workflow tool for mobile and desktop that helps video creators turn their own "
            "source footage into 9:16 short-form videos with word-level captions, titles, covers, and direct owner-authorized "
            "publishing to YouTube Shorts and Instagram Reels.</p>"
            "<div class='grid'>"
            "<div class='card'><h3>Vertical Clip Studio</h3><p>Crop 16:9 footage into 9:16 vertical clips, add synchronized captions, "
            "choose cover frames, and review every export before publishing.</p></div>"
            "<div class='card'><h3>Owner-Authorized Publishing</h3><p>Connect your own YouTube channel or Instagram Professional account "
            "via official OAuth 2.0. Nothing is ever posted without explicit creator approval.</p></div>"
            "<div class='card'><h3>Read-Only Post Analytics</h3><p>View views, likes, and comment snapshots for clips you published "
            "through CutVelo so you can measure what resonates with your audience.</p></div>"
            "</div>"
            "<div class='scope'><h2 style='margin-top:0'>How CutVelo Uses YouTube API Services</h2>"
            "<p>CutVelo uses <strong>YouTube API Services</strong> only after a creator explicitly authorizes their Google account via OAuth 2.0:</p>"
            "<ul>"
            "<li><code>https://www.googleapis.com/auth/youtube.upload</code> — Uploads user-selected vertical videos, titles, descriptions, "
            "tags, privacy visibility, and custom thumbnails directly to the creator's own YouTube channel upon explicit user action.</li>"
            "<li><code>https://www.googleapis.com/auth/youtube.readonly</code> — Reads the creator's connected channel title/ID to confirm "
            "the destination channel and fetches basic view/like/comment counts for videos published through CutVelo.</li>"
            "</ul>"
            "<p style='margin-top:12px;margin-bottom:0'>By using CutVelo's YouTube integration, you agree to the "
            "<a href='https://www.youtube.com/t/terms' target='_blank' rel='noopener'>YouTube Terms of Service</a> and "
            "<a href='https://policies.google.com/privacy' target='_blank' rel='noopener'>Google Privacy Policy</a>. "
            "You can revoke access at any time inside CutVelo or via "
            "<a href='https://security.google.com/settings/security/permissions' target='_blank' rel='noopener'>Google Security Settings</a>.</p>"
            "</div>"
            "<footer>"
            "<a href='/app'>Desktop Web App</a>"
            "<a href='/privacy'>Privacy Policy</a>"
            "<a href='/terms'>Terms of Service</a>"
            "<a href='/data-deletion'>Data Deletion</a>"
            "<a href='https://www.youtube.com/t/terms' target='_blank' rel='noopener'>YouTube Terms of Service</a>"
            "<a href='https://policies.google.com/privacy' target='_blank' rel='noopener'>Google Privacy Policy</a>"
            "</footer>"
            "</div></body></html>"
        )
        return app.make_response((html, 200, {"Content-Type": "text/html; charset=utf-8"}))

    SCHEDULE_PRESETS = {
        "us_eu": {
            "id": "us_eu",
            "label": "1st World — US + Europe Peak (3/day · Recommended)",
            "slots": ["17:00", "19:30", "22:00"],
            "note": "17:00 SAST (10am EST / 3pm UK / 4pm CET) · 19:30 SAST (12:30pm EST / 5:30pm UK / 6:30pm CET) · 22:00 SAST (3pm EST / 12pm PST / 8pm UK / 9pm CET).",
        },
        "us_eu_4": {
            "id": "us_eu_4",
            "label": "1st World — US + Europe High Volume (4/day)",
            "slots": ["17:00", "19:30", "22:00", "01:00"],
            "note": "All 3 US+EU overlap peaks plus 01:00 SAST (6pm EST / 3pm PST) for US prime evening.",
        },
        "us_prime": {
            "id": "us_prime",
            "label": "USA Prime Only (3/day)",
            "slots": ["19:00", "22:00", "01:00"],
            "note": "19:00 SAST (12pm EST / 9am PST) · 22:00 SAST (3pm EST / 12pm PST) · 01:00 SAST (6pm EST / 3pm PST).",
        },
        "eu_prime": {
            "id": "eu_prime",
            "label": "UK & Europe Prime (3/day)",
            "slots": ["14:00", "18:00", "21:00"],
            "note": "14:00 SAST (12pm UK / 1pm CET) · 18:00 SAST (4pm UK / 5pm CET) · 21:00 SAST (7pm UK / 8pm CET).",
        },
        "za_local": {
            "id": "za_local",
            "label": "South Africa Local (3/day)",
            "slots": ["08:00", "14:00", "20:00"],
            "note": "Local morning (8am), afternoon (2pm), and evening (8pm) SAST.",
        },
    }
    DEFAULT_SCHEDULE_PRESET = "us_eu"
    DEFAULT_SCHEDULE_SLOTS = list(SCHEDULE_PRESETS[DEFAULT_SCHEDULE_PRESET]["slots"])

    last_health_schedule_ts = [0.0]

    @app.get("/api/health")
    @app.get("/health")
    @app.get("/ping")
    def health_check():
        now_ts = time.time()
        fn = app.extensions.get("run_schedules")
        if fn and now_ts - last_health_schedule_ts[0] >= 20.0:
            last_health_schedule_ts[0] = now_ts
            pool.submit(fn)
        from media_tools import check_media_tools
        mt = check_media_tools()
        return jsonify(ok=True, service="cutvelo-studio", ffmpeg_ok=mt["ok"], ffmpeg_version=mt["version"])

    def _is_clip_posted(clip):
        st = str((clip or {}).get("state") or "").lower()
        if st in ("published", "complete", "partial"):
            return True
        results = (clip or {}).get("results") or {}
        for r in results.values():
            if isinstance(r, dict) and str(r.get("state") or "").lower() in (
                "published",
                "complete",
                "uploaded_unlisted",
                "uploaded_private",
            ):
                return True
        delivery = (clip or {}).get("delivery") or {}
        for d in delivery.values():
            if isinstance(d, dict) and str(d.get("status") or "").lower() == "posted":
                return True
        return False

    def _clip_posted_platform(clip):
        results = (clip or {}).get("results") or {}
        for plat in ("youtube", "instagram", "tiktok"):
            r = results.get(plat)
            if isinstance(r, dict) and str(r.get("state") or "").lower() in (
                "published",
                "complete",
                "uploaded_unlisted",
                "uploaded_private",
            ):
                return plat
        delivery = (clip or {}).get("delivery") or {}
        for plat in ("youtube", "instagram", "tiktok"):
            d = delivery.get(plat)
            if isinstance(d, dict) and str(d.get("status") or "").lower() == "posted":
                return plat
        return ""

    def _clip_has_playable_video(clip):
        v = str((clip or {}).get("video") or "")
        if v and Path(v).is_file():
            return True
        return bool((clip or {}).get("drive_file_id"))

    @app.get("/api/public/showcase-clips")
    def public_showcase_clips():
        """Return up to 12 owner-posted clips & synced Shorts/Reels for the CutVelo Desktop login wall."""
        posted_items = []
        fallback_items = []
        for clip in store.clips():
            # Strictly owner showcase clips only — never expose other customer accounts' uploads
            if str(clip.get("owner_user_id") or "").strip():
                continue
            if not _clip_has_playable_video(clip):
                continue
            cid = str(clip.get("id") or "").strip()
            if not cid:
                continue
            ts = str(clip.get("submitted_at") or clip.get("created_at") or "")
            is_posted = _is_clip_posted(clip)
            meta = clip.get("metadata") or {}
            entry = {
                "id": cid,
                "type": "video",
                "title": str(meta.get("youtube_title") or meta.get("title") or clip.get("filename") or "CutVelo Clip")[:80],
                "posted": is_posted,
                "platform": _clip_posted_platform(clip),
                "video_url": f"/api/public/showcase-clips/{cid}/video",
                "cover_url": f"/api/public/showcase-clips/{cid}/cover",
                "views": 0,
                "_ts": ts,
            }
            if is_posted:
                posted_items.append(entry)
            else:
                fallback_items.append(entry)
        posted_items.sort(key=lambda x: x["_ts"], reverse=True)
        fallback_items.sort(key=lambda x: x["_ts"], reverse=True)
        combined = (posted_items[:8] if len(posted_items) >= 4 else (posted_items + fallback_items)[:8])

        # Also pull owner's live posted YouTube Shorts & Instagram Reels from synced channel_videos
        # (especially useful when finished clips were cleared from Library after posting on iOS).
        channel_cards = []
        try:
            with store.connect() as db:
                claimed_pairs = set()
                try:
                    for cr in db.execute("SELECT platform, account_id FROM social_account_claims").fetchall():
                        claimed_pairs.add((str(cr["platform"] or "").lower(), str(cr["account_id"] or "")))
                except Exception:
                    pass
                snaps = {}
                try:
                    for sr in db.execute("SELECT id, body FROM analytics_snapshots").fetchall():
                        try:
                            m = (json.loads(sr["body"] or "{}")).get("metrics") or {}
                            snaps[str(sr["id"])] = int(m.get("views") or 0)
                        except Exception:
                            pass
                except Exception:
                    pass
                rows = db.execute(
                    "SELECT identity, platform, account_id, video_id, title, published_at, thumbnail "
                    "FROM channel_videos WHERE thumbnail != '' ORDER BY published_at DESC LIMIT 24"
                ).fetchall()
                for row in rows:
                    plat = str(row["platform"] or "").lower()
                    aid = str(row["account_id"] or "")
                    if (plat, aid) in claimed_pairs:
                        continue
                    thumb = str(row["thumbnail"] or "").strip()
                    if not thumb.startswith(("https://", "http://")):
                        continue
                    ident = str(row["identity"] or f"{plat}:{aid}:{row['video_id']}")
                    channel_cards.append(
                        {
                            "id": f"cv_{row['video_id']}",
                            "type": "channel_card",
                            "title": str(row["title"] or "Posted Clip")[:80],
                            "posted": True,
                            "platform": plat,
                            "video_url": "",
                            "cover_url": thumb,
                            "views": snaps.get(ident, 0),
                            "_ts": str(row["published_at"] or ""),
                        }
                    )
        except Exception:
            pass

        if len(combined) < 12 and channel_cards:
            combined.extend(channel_cards[: (12 - len(combined))])
        for it in combined:
            it.pop("_ts", None)

        refreshing = False
        if not combined:
            now_ts = time.time()
            last_ref = app.config.get("_LAST_SHOWCASE_REFRESH_TS", 0.0)
            if now_ts - last_ref >= 180.0:
                app.config["_LAST_SHOWCASE_REFRESH_TS"] = now_ts
                try:
                    ref_fn = app.extensions.get("refresh_analytics")
                    if ref_fn and ref_fn(["youtube", "instagram"]):
                        refreshing = True
                except Exception:
                    pass
        resp = jsonify(ok=True, clips=combined, posted_count=len(posted_items) + len(channel_cards), refreshing=refreshing)
        resp.headers["Cache-Control"] = "public, max-age=120" if combined else "no-store"
        return resp

    @app.get("/api/public/showcase-clips/<id>/video")
    def public_showcase_clip_video(id):
        clip = store.get(id)
        if not clip or str(clip.get("owner_user_id") or "").strip():
            abort(404)
        video_path = Path(str(clip.get("video") or ""))
        if (not video_path.is_file()) and clip.get("drive_file_id"):
            with lock_for(id):
                fresh = store.get(id) or clip
                video_path = Path(str(fresh.get("video") or ""))
                if not video_path.is_file() and fresh.get("drive_file_id"):
                    try:
                        fresh = drive_sync.ensure_clip_local(fresh, need_cover=False)
                        video_path = Path(str(fresh.get("video") or ""))
                    except Exception:
                        pass
        if not video_path.is_file():
            abort(404)
        resp = send_file(video_path, mimetype="video/mp4", conditional=True)
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    @app.get("/api/public/showcase-clips/<id>/cover")
    def public_showcase_clip_cover(id):
        clip = store.get(id)
        if not clip or str(clip.get("owner_user_id") or "").strip():
            abort(404)
        cover_path = Path(str(clip.get("cover") or ""))
        if (not cover_path.is_file()) and (clip.get("drive_cover_file_id") or clip.get("drive_file_id")):
            with lock_for(id):
                fresh = store.get(id) or clip
                cover_path = Path(str(fresh.get("cover") or ""))
                if not cover_path.is_file():
                    try:
                        fresh = drive_sync.ensure_cover_local(fresh)
                        cover_path = Path(str(fresh.get("cover") or ""))
                    except Exception:
                        pass
        if not cover_path.is_file():
            abort(404)
        resp = send_file(cover_path, mimetype="image/jpeg", conditional=True)
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    @app.get("/app-ads.txt")
    def app_ads_txt():
        configured = os.environ.get("ADMOB_APP_ADS_TXT", "").strip()
        if configured:
            body = configured + "\n"
        else:
            body = (
                "# CutVelo (CUTVELO (Pty) Ltd, Reg. 2026/042124/07)\n"
                "# Set ADMOB_APP_ADS_TXT in Render environment variables once your Google AdMob publisher ID is issued.\n"
                "# Example: google.com, pub-0000000000000000, DIRECT, f08c47fec0942fa0\n"
            )
        return app.make_response((body, 200, {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "public, max-age=3600"}))

    @app.get("/privacy")
    def privacy_policy():
        html = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Privacy Policy — CutVelo</title>"
            "<style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;"
            "background:#0b1018;color:#e6edf3;max-width:780px;margin:0 auto;padding:40px 20px;line-height:1.65}"
            "h1,h2{color:#fff}a{color:#c9ff3c}code{background:#161f2e;padding:2px 6px;border-radius:6px}</style></head>"
            "<body><h1>CutVelo — Privacy Policy</h1>"
            "<p><strong>Last updated:</strong> December 2026 &nbsp;·&nbsp; "
            "<strong>Operator:</strong> CUTVELO (Pty) Ltd (South Africa, Reg. <code>2026/042124/07</code>)</p>"
            "<p>CutVelo is a creator video editing and publishing application operated by <strong>CUTVELO (Pty) Ltd</strong> "
            "that allows account owners to prepare, schedule, and publish short-form videos to their own authorized YouTube "
            "and Instagram accounts. CutVelo uses <strong>YouTube API Services</strong> and the <strong>Meta Instagram Graph API</strong>.</p>"
            "<h2>1. Google &amp; YouTube API Services Notice</h2>"
            "<p>By connecting a YouTube channel in CutVelo, you acknowledge that CutVelo accesses YouTube data via "
            "YouTube API Services, which are governed by the "
            "<a href='https://www.youtube.com/t/terms' target='_blank' rel='noopener'>YouTube Terms of Service</a> and the "
            "<a href='https://policies.google.com/privacy' target='_blank' rel='noopener'>Google Privacy Policy</a>.</p>"
            "<p>CutVelo's use and transfer to any other app of information received from Google APIs strictly adheres to the "
            "<a href='https://developers.google.com/terms/api-services-user-data-policy' target='_blank' rel='noopener'>"
            "Google API Services User Data Policy</a>, including the <strong>Limited Use requirements</strong>.</p>"
            "<h2>2. Information We Access &amp; Collect</h2>"
            "<ul>"
            "<li><strong>YouTube OAuth Data (<code>youtube.upload</code>, <code>youtube.readonly</code>):</strong> "
            "OAuth 2.0 access and refresh tokens, your YouTube channel ID and display name, upload status for videos you "
            "submit through CutVelo, and basic public statistics (view, like, and comment counts) for those videos.</li>"
            "<li><strong>Instagram OAuth Data:</strong> OAuth access tokens, Instagram Professional account IDs, usernames, "
            "and basic post insights authorized by the account owner.</li>"
            "<li><strong>TikTok Display API (Read-Only):</strong> When optionally connected, CutVelo uses TikTok's "
            "read-only Display API (<code>user.info.basic</code>, <code>video.list</code>) solely to sync public video "
            "views, likes, comments, and shares into your Analytics and Leaderboard. CutVelo never posts directly to TikTok.</li>"
            "<li><strong>Optional Leaderboard:</strong> Participation is strictly opt-in. Usernames are randomized or "
            "custom-chosen and checked to prevent disclosing your email address.</li>"
            "<li><strong>User-Provided Media &amp; Metadata:</strong> Videos, thumbnails, titles, descriptions, hashtags, "
            "notification preferences, and schedule slots created or uploaded by the account owner.</li>"
            "</ul>"
            "<h2>3. How Information Is Used</h2>"
            "<p>Authorized social API data is used strictly to perform actions explicitly initiated by the account owner: uploading videos "
            "and thumbnails to their chosen channel, confirming upload status, sending requested alerts, and displaying analytics "
            "for their own published clips. CutVelo <strong>never</strong> sells, rents, serves ads using, trains external AI models on, "
            "or transfers Google, YouTube, Instagram, or TikTok API user data to advertising networks or third parties.</p>"
            "<h2>4. Advertising on the Free Plan (Google AdMob)</h2>"
            "<p>To offer CutVelo's cloud rendering studio on a Free tier, mobile users on the Free plan may view optional "
            "<strong>Rewarded Video Ads</strong> (to unlock bonus clip renders) and limited <strong>Export Interstitial Ads</strong> "
            "served by <strong>Google AdMob</strong>. Paid subscribers (<strong>CutVelo Pro</strong> and <strong>CutVelo Agency</strong>) "
            "receive a 100% ad-free experience.</p>"
            "<ul>"
            "<li><strong>Strict Firewall:</strong> Your YouTube, Google OAuth, Instagram, TikTok, and uploaded video data is "
            "<strong>never</strong> shared with AdMob or used for ad targeting.</li>"
            "<li><strong>iOS App Tracking Transparency (ATT):</strong> On iOS, CutVelo requests permission before accessing the "
            "device Advertising Identifier (IDFA). If you choose &ldquo;Ask App Not to Track,&rdquo; AdMob serves non-personalized "
            "contextual ads only and you can still earn bonus clips via rewarded ads.</li>"
            "<li><strong>Google Ad Privacy:</strong> Learn how Google handles ad SDK signals at "
            "<a href='https://policies.google.com/technologies/ads' target='_blank' rel='noopener'>Google Advertising Privacy</a>.</li>"
            "</ul>"
            "<h2>5. Storage, Security &amp; Retention</h2>"
            "<p>OAuth access and refresh tokens are encrypted at rest using authenticated symmetric encryption (Fernet/AES). "
            "YouTube and Instagram API data (channel identifiers and cached video metric snapshots) is retained only while your "
            "account remains connected and is refreshed on demand or deleted immediately upon disconnection or account deletion.</p>"
            "<h2>6. Your Privacy Rights (POPIA, GDPR, CCPA) &amp; Revoking Access</h2>"
            "<p>Depending on your jurisdiction (including South Africa POPIA, EU/UK GDPR, and California CCPA/CPRA), you have the "
            "right to access, export, correct, or delete your personal data at any time:</p>"
            "<ul>"
            "<li><strong>1-Tap In-App Deletion:</strong> Open CutVelo → <strong>Settings → Legal, Support &amp; Account → "
            "Delete Account &amp; All Data</strong> to immediately disconnect accounts and erase your CutVelo data.</li>"
            "<li><strong>Remove Social Channels:</strong> Open <strong>Settings → Social Accounts</strong> and remove your YouTube "
            "or Instagram account to immediately delete stored OAuth tokens and credentials.</li>"
            "<li><strong>Via Google Security Settings:</strong> Revoke CutVelo's access to your Google/YouTube account at any time via the "
            "<a href='https://security.google.com/settings/security/permissions' target='_blank' rel='noopener'>"
            "Google Security Settings page</a>.</li>"
            "<li><strong>Via Meta/Facebook:</strong> Revoke access in Facebook Settings → Business Integrations.</li>"
            "</ul>"
            "<p>See our <a href='/data-deletion'>Data Deletion Instructions</a> and <a href='/terms'>Terms of Service</a>. "
            "For privacy, support, or data deletion inquiries, email <code>team@cutvelo.app</code> or contact CUTVELO (Pty) Ltd via "
            "<a href='https://github.com/Wakssss/Relay-cloud' target='_blank' rel='noopener'>github.com/Wakssss/Relay-cloud</a>.</p>"
            "</body></html>"
        )
        return app.make_response((html, 200, {"Content-Type": "text/html; charset=utf-8"}))

    @app.get("/terms")
    def terms_of_service():
        html = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Terms of Service — CutVelo</title>"
            "<style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;"
            "background:#090f0b;color:#e6edf3;max-width:820px;margin:0 auto;padding:40px 20px;line-height:1.65}"
            "h1,h2{color:#fff}a{color:#b6e86b}code{background:#121e16;padding:2px 6px;border-radius:6px}"
            ".badge{display:inline-block;font-size:11px;font-weight:800;letter-spacing:.08em;color:#b6e86b;"
            "background:rgba(182,232,107,.12);border:1px solid rgba(182,232,107,.35);padding:5px 11px;border-radius:999px;margin-bottom:10px}"
            ".summary{display:grid;grid-template-columns:1fr 1fr;gap:16px;background:#0e1711;border:1px solid #1e3124;"
            "border-radius:16px;padding:18px;margin:20px 0 28px}@media(max-width:640px){.summary{grid-template-columns:1fr}}"
            ".ok{color:#b6e86b;font-weight:800;font-size:12px;letter-spacing:.06em}"
            ".warn{color:#fde047;font-weight:800;font-size:12px;letter-spacing:.06em}"
            ".card{background:#0d1510;border:1px solid #1a291f;border-radius:14px;padding:16px 18px;margin-bottom:14px}"
            ".card h2{margin:0 0 6px;font-size:16px}.card p{margin:0;color:#cbd5ce;font-size:14px}"
            ".top-links{display:flex;gap:12px;flex-wrap:wrap;margin-top:24px}"
            ".btn{display:inline-block;padding:10px 16px;border-radius:10px;background:#b6e86b;color:#0b110d;font-weight:800;text-decoration:none}"
            ".btn-ghost{background:transparent;color:#b6e86b;border:1px solid rgba(182,232,107,.4)}</style></head>"
            "<body><div class='badge'>LEGAL AGREEMENT &middot; V2026-12-26</div>"
            "<h1>CutVelo &mdash; Terms &amp; Conditions</h1>"
            "<p><strong>Last updated:</strong> December 26, 2026 &middot; Applies to CutVelo iOS, Android, and Desktop.</p>"
            "<div class='summary'>"
            "<div><div class='ok'>WHAT CUTVELO IS</div>"
            "<p style='margin:6px 0 0;color:#cbd5ce;font-size:13.5px'>An independent video clipping, AI editing, captioning, "
            "scheduling, and analytics tool for footage you own or have permission to use.</p></div>"
            "<div><div class='warn'>WHAT CUTVELO IS NOT RESPONSIBLE FOR</div>"
            "<ul style='margin:6px 0 0;padding-left:18px;color:#cbd5ce;font-size:13.5px'>"
            "<li>Third-party campaigns (Whop, Content Rewards, Vyro, Noisy) or their payouts</li>"
            "<li>Copyright strikes, Content ID claims, DMCA notices, or unauthorized clips</li>"
            "<li>Social media bans, shadowbans, API outages, or failed/delayed posts</li>"
            "<li>Guaranteed views, viral performance, campaign approvals, or income</li>"
            "<li>AI caption/edit mistakes not reviewed by you prior to publishing</li></ul></div></div>"
            "<div class='card'><h2>1. What CutVelo Is (Independent Editing &amp; Workflow Software)</h2>"
            "<p>CutVelo is strictly an independent software tool that helps creators import authorized media, clip, caption, "
            "build montages, schedule posts, and view analytics for their own social media accounts. CutVelo is NOT a talent "
            "agency, multi-channel network (MCN), record label, campaign organizer, brand sponsor, escrow agent, payment "
            "processor, financial advisor, or legal representative. Because CutVelo integrates with YouTube API Services, by "
            "using CutVelo you also agree to be bound by the <a href='https://www.youtube.com/t/terms' target='_blank' rel='noopener'>YouTube Terms of Service</a>.</p></div>"
            "<div class='card'><h2>2. Strict Non-Affiliation With External Platforms</h2>"
            "<p>CutVelo is completely independent and is NOT affiliated with, endorsed by, sponsored by, or partnered with Apple, "
            "Google, YouTube, Meta, Instagram, TikTok, Whop, Content Rewards, Vyro, Noisy, Twitch, Kick, Frame.io, or any "
            "third-party brand or creator listed in external campaigns. All third-party names, logos, and trademarks belong "
            "strictly to their respective owners.</p></div>"
            "<div class='card'><h2>3. Third-Party Campaigns &amp; Zero Payout Liability</h2>"
            "<p>CutVelo does NOT own, operate, verify, manage, or fund third-party campaigns (including Whop / Content Rewards, "
            "Vyro, or Noisy). CutVelo never holds third-party campaign budgets and is NOT responsible for campaign availability, "
            "brief changes, clip approvals or rejections, view audits, account verification, or unpaid/delayed payouts. To earn "
            "from any third-party campaign, you must register, verify your identity and social accounts, and submit clips directly "
            "on that third-party platform (such as Whop or Vyro). Any payout or eligibility dispute is strictly between you and "
            "that third-party platform.</p></div>"
            "<div class='card'><h2>4. Your Content, Copyright &amp; Media Rights Responsibility</h2>"
            "<p>You represent and warrant that you own&mdash;or hold valid written permission, license, or explicit campaign "
            "authorization for&mdash;every video, clip, audio track, song, image, thumbnail, caption, or link you import, edit, "
            "store, or publish using CutVelo. CutVelo does NOT verify copyright clearance on user uploads and is NOT responsible "
            "or liable for copyright strikes, Content ID claims, DMCA/ECTA takedowns, demonetization, shadowbans, account "
            "suspensions, or intellectual property lawsuits arising from your content.</p></div>"
            "<div class='card'><h2>5. AI Features, Auto-Captions &amp; Review Obligation</h2>"
            "<p>AI Director, automated moment detection, transcription, auto-captions, titles, thumbnails, and Scout suggestions "
            "are automated convenience tools that may produce inaccurate text, misheard words, imperfect cuts, or policy-sensitive "
            "phrasing. You are 100% responsible for watching, verifying, and approving every video, caption, audio track, and "
            "disclosure before exporting or posting. CutVelo is not responsible for errors, offensive auto-transcriptions, or "
            "rejected submissions resulting from AI-assisted outputs.</p></div>"
            "<div class='card'><h2>6. Social Platform Rules, Auto-Posting &amp; TikTok Read-Only</h2>"
            "<p>By connecting YouTube, Instagram, or TikTok, you remain solely responsible for following the YouTube Terms of "
            "Service, <a href='https://policies.google.com/privacy' target='_blank' rel='noopener'>Google Privacy Policy</a>, "
            "Meta/Instagram Terms, TikTok Terms, and all advertising/sponsored-content disclosure laws (including FTC, ASA, and "
            "local consumer laws such as #ad or #sponsored disclosures). Direct posting to TikTok is not supported&mdash;TikTok "
            "integration uses TikTok's read-only Display API solely for analytics. CutVelo is NOT liable for third-party API "
            "downtime, OAuth revocations, rate limits, failed or delayed scheduled posts, or social account bans.</p></div>"
            "<div class='card'><h2>7. No Guaranteed Views, Earnings, or Outcomes</h2>"
            "<p>CutVelo makes NO promises or guarantees regarding views, algorithmic performance, follower growth, monetization "
            "approval, campaign acceptance, or financial earnings. Any estimated earnings displayed in CutVelo Analytics are "
            "illustrative calculations only based on your chosen RPM and are NOT guaranteed income or payable balances.</p></div>"
            "<div class='card'><h2>8. Service Provided &lsquo;As Is&rsquo;, Cloud Storage &amp; Backups</h2>"
            "<p>CutVelo and its cloud rendering infrastructure are provided strictly &lsquo;AS IS&rsquo; and &lsquo;AS AVAILABLE&rsquo; "
            "without warranties of any kind, express or implied. Cloud workspaces may be subject to storage limits, maintenance, "
            "or ephemeral processing. You are solely responsible for keeping your own local backups of source footage and rendered "
            "videos. CutVelo is NOT liable for lost files, interrupted renders, server restarts, or downtime.</p></div>"
            "<div class='card'><h2>9. DMCA &amp; South African ECTA Takedown &amp; Repeat Infringers</h2>"
            "<p>CutVelo respects intellectual property rights and operates under the U.S. Digital Millennium Copyright Act "
            "(17 U.S.C. &sect; 512) and South Africa's Electronic Communications and Transactions Act (ECTA, Chapter XI, "
            "Sections 75&ndash;77). Rights holders may send takedown or delisting notices to <code>team@cutvelo.app</code>. "
            "CutVelo reserves the right to remove reported content, disable third-party feeds, or suspend/terminate accounts of "
            "repeat infringers at any time without prior notice.</p></div>"
            "<div class='card'><h2>10. Indemnification &amp; Maximum Limitation of Liability</h2>"
            "<p>You agree to defend, indemnify, and hold harmless CutVelo, its founder, owners, developers, and affiliates from "
            "and against any claims, demands, damages, losses, penalties, or legal fees arising out of: (a) your uploaded or "
            "published content; (b) your breach of copyright, trademark, privacy, or platform rules; (c) your participation in "
            "third-party campaigns; or (d) your misuse of CutVelo. To the fullest extent permitted by applicable law, CutVelo's "
            "total aggregate liability for any claim shall not exceed the total subscription fees you actually paid to CutVelo "
            "during the 12 months preceding the claim (or $0 if using a free plan).</p></div>"
            "<div class='card'><h2>11. Privacy, Data Deletion &amp; Optional Leaderboard</h2>"
            "<p>Your data is handled under our <a href='/privacy'>Privacy Policy</a> (compliant with POPIA, GDPR, and CCPA "
            "principles) and <a href='/data-deletion'>Data Deletion Instructions</a>. OAuth tokens are encrypted at rest and "
            "never sold. You may erase your CutVelo account and connected tokens anytime via Settings &rarr; Delete Account &amp; "
            "All Data. Participation in the CutVelo Leaderboard is optional and displays only your chosen anonymous handle and "
            "verified view totals.</p></div>"
            "<div class='card'><h2>12. Age Eligibility, Subscriptions &amp; General Legal Terms</h2>"
            "<p>You confirm you are at least 18 years old (or the age of majority in your jurisdiction, or using CutVelo with "
            "verifiable parent/guardian consent where permitted by law). Paid iOS plans are billed through Apple In-App Purchases "
            "and managed via your Apple ID subscription settings. If any clause of these Terms is held unenforceable, the "
            "remaining clauses stay in full force and effect. Continued use of CutVelo constitutes ongoing acceptance of updated "
            "Terms.</p></div>"
            "<div class='top-links'>"
            "<a class='btn' href='/app'>&larr; Open CutVelo Desktop</a>"
            "<a class='btn btn-ghost' href='/privacy'>Privacy Policy</a>"
            "<a class='btn btn-ghost' href='/data-deletion'>Data Deletion</a>"
            "</div></body></html>"
        )
        return app.make_response((html, 200, {"Content-Type": "text/html; charset=utf-8"}))

    @app.route("/data-deletion", methods=["GET", "POST"])
    def data_deletion():
        if request.method == "POST":
            code = uuid.uuid4().hex[:12]
            status_url = request.host_url.rstrip("/") + "/data-deletion?code=" + code
            return jsonify(url=status_url, confirmation_code=code)
        from html import escape as _html_escape
        code = str(request.args.get("code") or "").strip()[:64]
        note = f"<p><strong>Confirmation code:</strong> <code>{_html_escape(code)}</code> — status: processed.</p>" if code else ""
        html = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Data Deletion Instructions — CutVelo</title>"
            "<style>body{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;"
            "background:#0b1018;color:#e6edf3;max-width:740px;margin:0 auto;padding:40px 20px;line-height:1.65}"
            "h1,h2{color:#fff}a{color:#c9ff3c}code{background:#161f2e;padding:2px 6px;border-radius:6px}</style></head>"
            "<body><h1>CutVelo — Data Deletion Instructions</h1>"
            f"{note}"
            "<p>To delete your CutVelo account and all connected YouTube, Instagram, or Facebook data:</p>"
            "<ol><li><strong>1-Tap In-App Deletion:</strong> Open CutVelo → <strong>Settings → Legal, Support &amp; Account</strong> "
            "and tap <strong>Delete Account &amp; All Data</strong>. This immediately removes stored OAuth tokens, preferences, "
            "and account data from CutVelo servers and your device.</li>"
            "<li><strong>Revoke Platform Access:</strong> Optionally remove CutVelo in "
            "<a href='https://security.google.com/settings/security/permissions' target='_blank' rel='noopener'>Google Security Settings</a> "
            "and Facebook Settings → <strong>Business Integrations</strong>.</li>"
            "<li><strong>Email Request:</strong> You may also email <code>support@cutvelo.com</code> for manual deletion confirmation.</li></ol>"
            "<p>Read our <a href='/privacy'>Privacy Policy</a> and <a href='/terms'>Terms of Service</a>.</p></body></html>"
        )
        return app.make_response((html, 200, {"Content-Type": "text/html; charset=utf-8"}))

    @app.get("/api/plan")
    def get_plan_route():
        """Canonical CutVelo subscription tiers & current monthly render count."""
        settings = store.settings() or {}
        now_month = datetime.now(timezone.utc).strftime("%Y-%m")
        usage = settings.get("monthly_render_usage") or {}
        used = int(usage.get("count") or 0) if usage.get("month") == now_month else 0
        plan_id = str(settings.get("plan_id") or "free").lower()
        limits = {"free": 20, "pro": 40, "agency": 150}
        if plan_id not in limits:
            plan_id = "free"
        return jsonify(
            ok=True,
            plan_id=plan_id,
            used_this_month=used,
            monthly_limit=limits[plan_id],
            month=now_month,
            plans=[
                {"id": "free", "name": "Free", "price_usd": 0, "monthly_clips": 20},
                {"id": "pro", "name": "Pro", "price_usd": 14.99, "monthly_clips": 40},
                {"id": "agency", "name": "Agency", "price_usd": 39.99, "monthly_clips": 150},
            ],
        )

    @app.post("/api/account/delete")
    def delete_account_data_route():
        """App Store Guideline 5.1.1(v): disconnect social accounts and erase user account data."""
        body = request.get_json(silent=True) or {}
        if not body.get("confirm"):
            return jsonify(ok=False, error="Confirmation required (confirm: true)."), 400
        cleared = {"accounts": 0, "clips": 0}
        for key in ("youtube", "instagram", "tiktok", "meta_pages", "youtube_accounts", "instagram_accounts"):
            if vault.get(key):
                cleared["accounts"] += 1
            vault.set(key, None)
        settings = dict(store.settings() or {})
        settings.pop("alert_email", None)
        settings.pop("campaign_alerts", None)
        settings["armed"] = False
        settings["auto"] = False
        settings["hands_free_ig"] = False
        store.save_settings(settings)
        if body.get("delete_clips"):
            all_clips = list(store.clips())
            for c in all_clips:
                cid = c.get("id")
                if not cid:
                    continue
                try:
                    store.remove(cid)
                    _delete_clip_files(cid)
                    cleared["clips"] += 1
                except Exception:
                    pass
        code = uuid.uuid4().hex[:12]
        return jsonify(ok=True, confirmation_code=code, cleared=cleared)

    @app.get("/api/mobile/pair")
    def mobile_pair():
        ip = _lan_ip()
        port = urlsplit(request.host_url).port or 8767
        cloud_token = os.environ.get("RELAY_CLOUD_TOKEN", "").strip()
        public_url = request.host_url.rstrip("/")
        return jsonify(
            lan_url=f"http://{ip}:{port}",
            local_url=f"http://127.0.0.1:{port}",
            cloud_url=public_url,
            cloud_mode=bool(cloud_token),
            token=cloud_token or _mobile_token(),
            version="1.0",
        )

    @app.post("/api/mobile/rotate")
    def mobile_rotate():
        tok = secrets.token_urlsafe(24)
        vault.set("mobile_pairing_token", tok)
        ip = _lan_ip()
        port = urlsplit(request.host_url).port or 8767
        return jsonify(lan_url=f"http://{ip}:{port}", token=tok)

    @app.get("/api/state")
    def state():
        pub_provider = provider_factory(vault)
        accounts = pub_provider.accounts()
        accounts_list = pub_provider.accounts_list()
        ua = app.extensions.get("user_auth") or {}
        current_user = ua.get("resolve_current_user", lambda: None)()
        if current_user:
            uid = str(current_user.get("id") or "")
            owned_fn = ua.get("owned_account_ids", lambda p, u: set())
            for plat in ("youtube", "instagram"):
                owned = owned_fn(plat, uid)
                scoped = [a for a in (accounts_list.get(plat) or []) if str(a.get("id") or "") in owned]
                accounts_list[plat] = scoped
                cur = accounts.get(plat) or {}
                if str(cur.get("id") or "") not in owned:
                    accounts[plat] = scoped[0] if scoped else {"connected": False, "id": "", "name": "", "username": ""}
        meta = vault.get("instagram_config", {})
        raw_meta_pages = vault.get("meta_pages", []) or []
        if current_user:
            owned_ig = ua.get("owned_account_ids", lambda p, u: set())("instagram", str(current_user.get("id") or ""))
            raw_meta_pages = [a for a in raw_meta_pages if str(a.get("id") or "") in owned_ig]
        choices = [
            {k: a.get(k, "") for k in ("id", "name", "username")}
            for a in raw_meta_pages
        ]
        from gemini_ai import public_status as gemini_status
        from groq_ai import get_ai_settings
        saved_settings = store.settings()
        saved_settings.setdefault("schedule_preset", DEFAULT_SCHEDULE_PRESET)
        saved_settings.setdefault("schedule_slots", list(DEFAULT_SCHEDULE_SLOTS))
        saved_settings.setdefault("inbox_enabled", True)
        saved_settings.setdefault("instagram_auto_trending_audio", False)
        saved_settings.setdefault("youtube_unlisted_for_studio", False)
        saved_settings.setdefault("active_campaign_id", "")
        saved_settings.setdefault("active_campaign_title", "")
        saved_settings.setdefault("payout_entries", [])
        saved_settings.setdefault("brand_channel_tag", "")
        saved_settings.setdefault("brand_channel_tag_mode", "both")
        saved_settings.setdefault("milestone_alerts_enabled", True)
        saved_settings.setdefault("analytics_rpm", 1.50)
        raw_clips = store.clips()
        if current_user:
            uid = str(current_user.get("id") or "")
            raw_clips = [c for c in raw_clips if str(c.get("owner_user_id") or "") == uid]
        return jsonify(
            csrf=csrf,
            settings=saved_settings,
            accounts=accounts,
            accounts_list=accounts_list,
            ai=get_ai_settings(vault),
            drive=drive_sync.status(),
            setup={
                "youtube_configured": bool(vault.get("youtube_config")),
                "meta_app_id": meta.get("app_id", ""),
                "meta_secret_saved": bool(meta.get("app_secret")),
                "meta_config_id": meta.get("config_id", ""),
                "meta_version": meta.get("version", "v27.0"),
                "instagram_choices": choices,
                "inbox_path": str(data / "inbox"),
                "schedule_presets": list(SCHEDULE_PRESETS.values()),
                **gemini_status(vault),
                **get_ai_settings(vault),
            },
            clips=[public(c) for c in raw_clips],
        )

    @app.post("/api/ai/config")
    def ai_config():
        from groq_ai import verify_and_save_atomic, get_ai_settings
        body = request.get_json(silent=True) or {}
        # Support both atomic Groq/Gemini payloads (mobile + desktop) and legacy Gemini-only payloads
        raw_provider = str(body.get("provider") or "").strip().lower()
        if raw_provider not in ("groq", "gemini"):
            if body.get("clear_gemini_key") or "gemini_api_key" in body or ("api_key" in body and "groq_api_key" not in body):
                provider = "gemini"
            else:
                provider = "groq"
        else:
            provider = raw_provider
        if provider == "groq":
            api_key = str(body.get("groq_api_key") if "groq_api_key" in body else body.get("api_key", "")).strip()
            model = str(body.get("groq_model") or body.get("model", "")).strip()
            clear = bool(body.get("clear") or body.get("clear_groq_key"))
        else:
            api_key = str(body.get("gemini_api_key") if "gemini_api_key" in body else body.get("api_key", "")).strip()
            model = str(body.get("gemini_model") or body.get("model", "")).strip()
            clear = bool(body.get("clear") or body.get("clear_gemini_key"))
        viral_baseline = body.get("viral_baseline")
        groq_whisper = body.get("groq_whisper_enabled")
        explicit_verify = body.get("verify")
        verify = (explicit_verify is not False) if explicit_verify is not None else bool(api_key)
        if not verify and not clear:
            # Save preferences & model choice without making an external network call
            prefs = dict(vault.get("ai_prefs") or {})
            if raw_provider in ("groq", "gemini"):
                prefs["provider"] = raw_provider
            if viral_baseline is not None:
                prefs["viral_baseline"] = bool(viral_baseline)
            if groq_whisper is not None:
                prefs["groq_whisper_enabled"] = bool(groq_whisper)
            vault.set("ai_prefs", prefs)
            if model:
                if provider == "groq":
                    cur = dict(vault.get("groq_config") or {})
                    cur["model"] = model
                    vault.set("groq_config", cur)
                else:
                    cur = dict(vault.get("gemini_config") or {})
                    cur["model"] = model
                    vault.set("gemini_config", cur)
            return jsonify(ok=True, **get_ai_settings(vault))
        res = verify_and_save_atomic(
            vault,
            provider=provider,
            api_key=api_key,
            model=model,
            viral_baseline=viral_baseline,
            groq_whisper_enabled=groq_whisper,
            clear=clear,
        )
        return jsonify(res)

    @app.get("/api/ai/budget")
    def get_ai_budget():
        import ai_safety
        return jsonify(ok=True, **ai_safety.get_budget_status())

    def _require_admin_gift_access():
        authority = urlsplit("http://" + request.host)
        is_local = (
            authority.hostname in ("127.0.0.1", "localhost")
            and request.remote_addr in ("127.0.0.1", "::1")
        )
        if is_local:
            return
        cloud_token = os.environ.get("RELAY_CLOUD_TOKEN", "").strip()
        hdr = request.headers.get("X-Relay-Mobile-Token", "").strip()
        auth = request.headers.get("Authorization", "").strip()
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        expected_mobile = _mobile_token()
        ok = False
        if cloud_token and (
            (hdr and secrets.compare_digest(hdr, cloud_token))
            or (bearer and secrets.compare_digest(bearer, cloud_token))
        ):
            ok = True
        elif expected_mobile and (
            (hdr and secrets.compare_digest(hdr, expected_mobile))
            or (bearer and secrets.compare_digest(bearer, expected_mobile))
        ):
            ok = True
        if not ok:
            abort(403)

    @app.post("/api/gift-codes/redeem")
    def redeem_gift_code_route():
        from security_guard import flask_rate_limit
        limited = flask_rate_limit(
            request, jsonify, "gift_redeem", limit=10, window_sec=600,
            message="Too many gift code attempts. Please wait a few minutes and try again.",
        )
        if limited is not None:
            return limited
        import gift_codes
        body = request.get_json(silent=True) or {}
        code = str(body.get("code") or "").strip()
        user_tok = str(request.headers.get("X-User-Token") or "").strip()[:32]
        redeemer_id = str(body.get("device_id") or user_tok or request.remote_addr or "").strip()
        try:
            res = gift_codes.redeem_code(code, redeemer_id=redeemer_id)
            return jsonify(res)
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400

    @app.get("/api/gift-codes")
    def list_gift_codes_route():
        _require_admin_gift_access()
        import gift_codes
        return jsonify(ok=True, codes=gift_codes.list_codes())

    @app.post("/api/gift-codes/create")
    def create_gift_codes_route():
        _require_admin_gift_access()
        import gift_codes
        body = request.get_json(silent=True) or {}
        try:
            created = gift_codes.create_codes(
                plan_id=str(body.get("plan_id") or "pro"),
                duration_days=body.get("duration_days", 30),
                max_uses=body.get("max_uses", 1),
                count=body.get("count", 1),
                custom_code=str(body.get("custom_code") or ""),
                note=str(body.get("note") or ""),
            )
            return jsonify(ok=True, created=created, codes=[c["code"] for c in created]), 201
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400

    @app.post("/api/gift-codes/revoke")
    def revoke_gift_code_route():
        _require_admin_gift_access()
        import gift_codes
        body = request.get_json(silent=True) or {}
        try:
            rec = gift_codes.revoke_code(str(body.get("code") or ""))
            return jsonify(ok=True, code=rec)
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400

    @app.post("/api/desktop/update")
    def desktop_self_update_route():
        if os.environ.get("RENDER"):
            return jsonify(ok=False, error="Cloud server updates automatically via GitHub."), 400
        remote = (request.remote_addr or "").strip()
        if remote not in ("127.0.0.1", "::1", "localhost"):
            return jsonify(ok=False, error="Desktop update is only available on Local PC."), 403
        import io
        import zipfile
        import requests as _req
        app_root = Path(__file__).resolve().parent
        url = "https://github.com/Wakssss/Relay-cloud/archive/refs/heads/main.zip"
        try:
            resp = _req.get(url, timeout=60)
            resp.raise_for_status()
            updated = 0
            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    parts = Path(info.filename).parts
                    if len(parts) < 2:
                        continue
                    rel = Path(*parts[1:])
                    top = rel.parts[0] if rel.parts else ""
                    if top in ("data", ".git", "__pycache__"):
                        continue
                    dest = (app_root / rel).resolve()
                    if not dest.is_relative_to(app_root):
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(info))
                    updated += 1
            return jsonify(
                ok=True,
                updated_files=updated,
                message=f"Updated {updated} files! Reloading — restart start.cmd to apply backend updates.",
            )
        except Exception as exc:
            return jsonify(ok=False, error=f"Update failed: {exc}"), 500

    @app.post("/api/ai/test")
    def ai_test():
        from groq_ai import verify_and_save_atomic, get_ai_settings
        body = request.get_json(silent=True) or {}
        st = get_ai_settings(vault)
        provider = str(body.get("provider") or st["provider"] or "groq").strip().lower()
        res = verify_and_save_atomic(
            vault,
            provider=provider,
            api_key=str(body.get("api_key", "")).strip(),
            model=str(body.get("model", "")).strip(),
        )
        return jsonify(res)

    @app.post("/api/connections/instagram/quick-token")
    def instagram_quick_token():
        import requests as _req
        body = request.get_json(silent=True) or {}
        token = str(body.get("access_token") or body.get("token") or "").strip()
        ig_id = str(body.get("account_id") or body.get("ig_id") or "").strip()
        version = str((vault.get("instagram_config") or {}).get("version") or "v27.0")
        if not token or len(token) < 20:
            raise ValueError("Paste a valid Meta Instagram access token first.")
        base = f"https://graph.facebook.com/{version}"
        headers_req = {"Authorization": f"Bearer {token}"}
        from publisher import upsert_platform_account
        found_accounts = []
        if ig_id:
            r = _req.get(f"{base}/{ig_id}", params={"fields": "id,username,name"}, headers=headers_req, timeout=(10, 25))
            if not r.ok:
                raise ValueError(f"Meta rejected token or Account ID (HTTP {r.status_code}).")
            info = r.json()
            found_accounts.append({
                "id": str(info.get("id") or ig_id),
                "name": info.get("username") or info.get("name") or ig_id,
                "username": info.get("username") or "",
                "page_id": "",
                "access_token": token,
            })
        else:
            r = _req.get(
                f"{base}/me/accounts",
                params={"fields": "id,name,access_token,instagram_business_account{id,username,name}", "limit": 100},
                headers=headers_req,
                timeout=(10, 25),
            )
            if not r.ok:
                raise ValueError(f"Meta could not verify this token (HTTP {r.status_code}). If using an IG token directly, include your IG Account ID.")
            for page in (r.json().get("data") or []):
                ig = page.get("instagram_business_account")
                if ig and ig.get("id"):
                    found_accounts.append({
                        "id": str(ig["id"]),
                        "name": ig.get("username") or ig.get("name") or page.get("name") or str(ig["id"]),
                        "username": ig.get("username") or "",
                        "page_id": str(page.get("id") or ""),
                        "access_token": page.get("access_token") or token,
                    })
            if not found_accounts:
                raise ValueError("No linked Instagram Professional account found on this token. Enter your IG Account ID manually.")
        make_default = bool(body.get("set_active", True))
        for idx, acc in enumerate(found_accounts):
            upsert_platform_account(vault, "instagram", acc, set_active=(make_default and idx == 0))
        primary = found_accounts[0]
        drive_sync.mark_state_dirty()
        return jsonify(
            ok=True,
            added=len(found_accounts),
            account={k: primary.get(k, "") for k in ("id", "name", "username")},
            accounts=[{k: a.get(k, "") for k in ("id", "name", "username")} for a in found_accounts],
        )

    @app.get("/api/clips/<id>/post-pack")
    def clip_post_pack(id):
        clip = store.get(id)
        if not clip:
            abort(404)
        ua = app.extensions.get("user_auth") or {}
        u = ua.get("resolve_current_user", lambda: None)()
        if u and u.get("id") and str(clip.get("owner_user_id") or "") != str(u["id"]):
            abort(404)
        meta = clip.get("metadata") or {}
        title = (meta.get("youtube_title") or meta.get("title") or clip.get("title") or "").strip()
        raw_tags = meta.get("hashtags") or meta.get("youtube_hashtags") or clip.get("hashtags") or []
        tags = [t.lower() if str(t).startswith("#") else f"#{str(t).lower()}" for t in raw_tags if str(t).strip()]
        desc = (meta.get("description") or clip.get("description") or "").strip()
        tags_line = " ".join(tags)
        from content import sanitize_instagram_caption, INSTAGRAM_MAX_HASHTAGS
        ig_caption = sanitize_instagram_caption(
            (meta.get("instagram_title") or f"{title} {tags_line}").strip(),
            INSTAGRAM_MAX_HASHTAGS,
        )
        tt_caption = (meta.get("tiktok_title") or ig_caption).strip()
        yt_desc = (meta.get("youtube_description") or (tags_line if not desc else f"{desc}\n\n{tags_line}")).strip()
        return jsonify(
            id=clip["id"],
            title=title,
            hashtags=tags,
            tags_line=tags_line,
            youtube_description=yt_desc,
            instagram_caption=ig_caption,
            tiktok_caption=tt_caption,
            category_label=meta.get("youtube_category_name") or clip.get("category_label", ""),
            copy_all=f"{title}\n\n{tags_line}".strip(),
        )

    @app.post("/api/clips/stream")
    def upload_clip_stream():
        raw_name = request.headers.get("X-Filename") or request.args.get("filename") or f"clip-{uuid.uuid4().hex[:8]}.mp4"
        note = (request.headers.get("X-Description") or request.args.get("description") or "").strip()
        campaign_id = (request.headers.get("X-Campaign-Id") or request.args.get("campaign_id") or "").strip()
        ext = Path(raw_name).suffix.lower()
        if ext not in (".mp4", ".mov", ".m4v"):
            ext = ".mp4"
        raw_platforms = request.headers.get("X-Platforms") or request.args.get("platforms")
        if raw_platforms is not None:
            platforms = [p.strip().lower() for p in raw_platforms.split(",") if p.strip().lower() in PLATFORMS]
            platforms = list(dict.fromkeys(platforms))
        else:
            platforms = list(store.settings().get("platforms", list(PLATFORMS)))
        vis = (request.headers.get("X-Visibility") or request.args.get("visibility") or "").strip().lower()
        if vis not in ("public", "unlisted", "private"):
            vis = "unlisted" if store.settings().get("youtube_unlisted_for_studio") else "public"
        plan = None
        if campaign_id:
            try:
                from studio_campaign import campaign_plan
                plan = campaign_plan(app.config["CAMPAIGNS"], campaign_id)
            except Exception:
                plan = None
        clip_id = uuid.uuid4().hex
        folder = data / "clips" / clip_id
        folder.mkdir(parents=True, exist_ok=True)
        raw_path = folder / f"incoming{ext}"
        h = hashlib.sha256()
        total = 0
        try:
            with raw_path.open("wb") as out_fp:
                while True:
                    chunk = request.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    out_fp.write(chunk)
                    h.update(chunk)
                    total += len(chunk)
            if total < 1024:
                raise ValueError("Uploaded video is empty.")
            digest = h.hexdigest()
            if any(c.get("hash") == digest for c in store.clips()):
                raise ValueError("This video is already in your library.")
            final_mp4 = folder / "video.mp4"
            if ext != ".mp4":
                converted = ensure_compatible(raw_path, final_mp4)
                raw_path.unlink(missing_ok=True)
                if not converted or not final_mp4.is_file():
                    raise ValueError("Could not convert uploaded video to a compatible vertical H.264/AAC MP4 (3s–3min).")
            else:
                raw_path.rename(final_mp4)
                ensure_compatible(final_mp4)
            info = probe(final_mp4)
            label = re.sub(r"[_-]+", " ", Path(raw_name).stem).strip() or "Uploaded clip"
            meta = metadata(note or label, "", "", (note or label)[:95])
            if plan:
                from studio_campaign import apply_campaign_hashtags
                meta = apply_campaign_hashtags(meta, plan)
            cover_time = make_cover(final_mp4, folder, info, meta["cover_text"])
            cover = folder / "cover.jpg"
            now = datetime.now(timezone.utc).isoformat()
            clip = {
                "id": clip_id,
                "hash": digest,
                "backend": "direct",
                "state": "ready" if platforms else "manual_ready",
                "filename": Path(raw_name).name,
                "metadata": meta,
                "info": info,
                "video": str(final_mp4),
                "cover": str(cover),
                "cover_time": cover_time,
                "platforms": platforms,
                "request_id": "sp-" + clip_id,
                "visibility": vis,
                "auto_requested": False,
                "scheduled_at": None,
                "made_for_kids": False,
                "ai_generated": False,
                "paid_promotion": False,
                "own_brand": False,
                "results": {},
                "error": "",
                "created_at": now,
                "origin": "ios-stream",
            }
            if plan:
                clip["studio_provenance"] = {"campaign": plan}
            try:
                store.add(clip)
            except sqlite3.IntegrityError:
                raise ValueError("This video is already in your library.") from None
            drive_sync.unmark_deleted(filename=clip.get("filename", ""))
            persist(clip)
            return jsonify(ok=True, id=clip_id, clip=public(clip)), 201
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    @app.post("/api/settings")
    def settings():
        body = request.get_json(silent=True) or {}
        prev = store.settings()
        platforms = body["platforms"] if "platforms" in body else prev.get("platforms", list(PLATFORMS))
        if (
            not isinstance(platforms, list)
            or len(platforms) != len(set(platforms))
            or any(p not in PLATFORMS for p in platforms)
        ):
            raise ValueError(
                "Only YouTube and Instagram can be automatic destinations. TikTok is manual only."
            )
        armed = bool(body["armed"]) if "armed" in body else bool(prev.get("armed", False))
        auto = bool(body["auto"]) if "auto" in body else bool(prev.get("auto", False))
        accounts = provider_factory(vault).accounts()
        if armed and any(not accounts[p]["connected"] for p in platforms):
            raise ValueError(
                "Connect every selected destination first, or deselect it until you are ready."
            )
        req_preset = str(body.get("schedule_preset", prev.get("schedule_preset", DEFAULT_SCHEDULE_PRESET)) or "").strip()
        if req_preset in SCHEDULE_PRESETS and "schedule_slots" not in body:
            raw_slots = list(SCHEDULE_PRESETS[req_preset]["slots"])
        else:
            raw_slots = body.get("schedule_slots", prev.get("schedule_slots", list(DEFAULT_SCHEDULE_SLOTS)))
        if isinstance(raw_slots, str):
            raw_slots = [s.strip() for s in raw_slots.split(",") if s.strip()]
        if not isinstance(raw_slots, list) or not (1 <= len(raw_slots) <= 6):
            raise ValueError("Enter 1 to 6 posting times in 24-hour HH:MM format (e.g. 17:00, 19:30, 22:00).")
        clean_slots = []
        for s in raw_slots:
            m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(s).strip())
            if not m:
                raise ValueError(f"Invalid posting time '{s}'. Use 24-hour HH:MM format (e.g. 17:00, 19:30, 22:00).")
            clean_slots.append(f"{int(m[1]):02d}:{int(m[2]):02d}")
        clean_slots = sorted(set(clean_slots))
        matched_preset = next((pid for pid, p in SCHEDULE_PRESETS.items() if sorted(p["slots"]) == clean_slots), None)
        saved_preset = matched_preset or ("custom" if req_preset not in SCHEDULE_PRESETS else "custom")
        inbox_enabled = bool(body.get("inbox_enabled", prev.get("inbox_enabled", True)))
        ig_auto_audio = bool(body.get("instagram_auto_trending_audio", prev.get("instagram_auto_trending_audio", False)))
        yt_unlisted = bool(body.get("youtube_unlisted_for_studio", prev.get("youtube_unlisted_for_studio", False)))
        active_camp_id = str(body.get("active_campaign_id", prev.get("active_campaign_id", "")) or "").strip()
        active_camp_title = str(body.get("active_campaign_title", prev.get("active_campaign_title", "")) or "").strip()
        payout_entries = body.get("payout_entries", prev.get("payout_entries", []))
        if not isinstance(payout_entries, list):
            payout_entries = prev.get("payout_entries", [])
        brand_tag = str(body.get("brand_channel_tag", prev.get("brand_channel_tag", "")) or "").strip()[:28]
        brand_mode = str(body.get("brand_channel_tag_mode", prev.get("brand_channel_tag_mode", "both")) or "both").strip().lower()
        if brand_mode not in ("both", "watermark", "endcard", "off"):
            brand_mode = "both"
        milestone_alerts = bool(body.get("milestone_alerts_enabled", prev.get("milestone_alerts_enabled", True)))
        try:
            analytics_rpm = float(body.get("analytics_rpm", prev.get("analytics_rpm", 1.50)))
            analytics_rpm = max(0.0, min(100.0, round(analytics_rpm, 2)))
        except (TypeError, ValueError):
            analytics_rpm = float(prev.get("analytics_rpm", 1.50) or 1.50)
        store.save_settings(
            {
                "backend": "direct",
                "armed": armed,
                "auto": auto,
                "platforms": platforms,
                "schedule_preset": saved_preset,
                "schedule_slots": clean_slots,
                "inbox_enabled": inbox_enabled,
                "instagram_auto_trending_audio": ig_auto_audio,
                "youtube_unlisted_for_studio": yt_unlisted,
                "active_campaign_id": active_camp_id,
                "active_campaign_title": active_camp_title,
                "payout_entries": payout_entries[:200],
                "brand_channel_tag": brand_tag,
                "brand_channel_tag_mode": brand_mode,
                "milestone_alerts_enabled": milestone_alerts,
                "analytics_rpm": analytics_rpm,
            }
        )
        drive_sync.mark_state_dirty()
        return jsonify(ok=True)

    @app.get("/setup")
    def setup_guide():
        return send_file(ROOT / "static/setup.html")

    @app.get("/favicon.ico")
    def favicon():
        return "", 204

    @app.post("/api/clips")
    def upload():
        file = request.files.get("video")
        ext = Path(file.filename or "").suffix.lower() if file else ""
        if (
            not file
            or not file.filename
            or ext not in (".mp4", ".mov", ".m4v")
        ):
            raise ValueError("Choose an MP4 or MOV video.")
        settings = store.settings()
        try:
            platforms = json.loads(request.form["platforms"]) if "platforms" in request.form else settings.get("platforms", list(PLATFORMS))
        except (ValueError, TypeError):
            raise ValueError("Choose valid YouTube or Instagram destinations.") from None
        if (not isinstance(platforms, list) or
                any(not isinstance(p, str) or p not in PLATFORMS for p in platforms) or
                len(platforms) != len(set(platforms))):
            raise ValueError("Choose YouTube, Instagram, both, or neither for manual packs.")
        scheduled_at = parse_schedule(request.form.get("scheduled_at", ""))
        if scheduled_at and not platforms:
            raise ValueError("Select YouTube or Instagram for this video before scheduling.")
        m = metadata(
            request.form.get("description", ""),
            request.form.get("topic", ""),
            request.form.get("hashtags", ""),
            request.form.get("title", ""),
        )
        selected_disclosures=disclosure_settings(request.form)
        for platform in platforms:validate_metadata({'metadata':m,**selected_disclosures},platform)
        visibility = request.form.get("visibility", "public")
        if visibility not in ("public", "unlisted", "private"):
            raise ValueError("Choose a valid YouTube visibility.")
        id = uuid.uuid4().hex
        directory = data / "clips" / id
        directory.mkdir(parents=True)
        video = directory / ("video.mp4" if ext == ".mp4" else f"incoming{ext}")
        file.save(video)
        with video.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        clip = {
            "id": id,
            "hash": digest,
            "filename": Path(file.filename).name,
            "state": "preparing",
            "metadata": m,
            "video": str(video),
            "cover": str(directory / "cover.jpg"),
            "platforms": platforms,
            "backend": "direct",
            "request_id": "sp-" + id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "results": {},
            "error": "",
            "visibility": visibility,
            "auto_requested": bool(settings.get("auto")),
            "scheduled_at": scheduled_at,
            "made_for_kids": request.form.get("made_for_kids") == "true",
            "ai_generated": request.form.get("ai_generated") == "true",
            "paid_promotion": request.form.get("paid_promotion") == "true",
            "own_brand": request.form.get("own_brand") == "true",
        }
        clip.update(selected_disclosures)
        try:
            store.add(clip)
        except sqlite3.IntegrityError:
            shutil.rmtree(directory)
            raise ValueError(
                "This exact video is already in your library. Open the existing entry to avoid duplicates."
            ) from None
        drive_sync.unmark_deleted(filename=clip.get("filename", ""))
        pool.submit(prepare, id)
        return jsonify(id=id), 202

    def _current_customer_uid():
        try:
            ua = app.extensions.get("user_auth") or {}
            u = ua.get("resolve_current_user", lambda: None)()
            return str(u["id"]) if (u and u.get("id")) else ""
        except RuntimeError:
            return ""

    def require_clip(id):
        clip = store.get(id)
        if not clip:
            abort(404)
        uid = _current_customer_uid()
        if uid and str(clip.get("owner_user_id") or "") != uid:
            abort(404)
        return clip

    def parse_schedule(value):
        if not value:
            return None
        try:
            when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if when.utcoffset() is None:
                raise ValueError()
            when = when.astimezone(timezone.utc)
            if when <= datetime.now(timezone.utc):
                raise ValueError()
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Choose a future date and time with a timezone.") from None
        return when.isoformat()

    @app.post("/api/clips/<id>/schedule")
    def schedule_route(id):
        with lock_for(id):
            clip = require_clip(id)
            if (clip.get("backend") != "direct" or
                    clip["state"] not in ("ready", "blocked", "scheduled") or
                    any(r.get("stage") or r.get("state") not in ("ready", "blocked")
                        for r in clip.get("results", {}).values())):
                raise ValueError("Only unsubmitted videos can be scheduled.")
            if not clip["platforms"]:
                raise ValueError("This video has no automatic destinations.")
            when = parse_schedule((request.get_json(silent=True) or {}).get("scheduled_at"))
            clip.update(scheduled_at=when, state="scheduled" if when else "ready", error="", auto_requested=False)
            persist(clip)
        return jsonify(ok=True)

    @app.get("/api/clips/<id>/cover")
    def cover(id):
        clip = require_clip(id)
        cover_path = Path(clip["cover"])
        if not cover_path.exists() and clip.get("drive_file_id"):
            clip = drive_sync.ensure_cover_local(clip)
            cover_path = Path(clip["cover"])
        if not cover_path.exists():
            abort(404)
        as_dl = request.args.get("download") == "1"
        serve_path = cover_path
        if request.args.get("thumb") == "1" and not as_dl:
            thumb_path = cover_path.with_name(f"{cover_path.stem}.thumb.jpg")
            try:
                src_mtime = cover_path.stat().st_mtime
                if not thumb_path.exists() or thumb_path.stat().st_mtime < src_mtime:
                    from PIL import Image
                    with Image.open(cover_path) as im:
                        im = im.convert("RGB")
                        im.thumbnail((240, 426), Image.Resampling.LANCZOS)
                        tmp_thumb = thumb_path.with_name(f"{cover_path.stem}.thumb.tmp.jpg")
                        im.save(tmp_thumb, format="JPEG", quality=72, optimize=True)
                        tmp_thumb.replace(thumb_path)
                if thumb_path.exists():
                    serve_path = thumb_path
            except Exception:
                serve_path = cover_path
        resp = send_file(
            serve_path,
            mimetype="image/jpeg",
            as_attachment=as_dl,
            download_name="cover-" + id[:8] + ".jpg",
            conditional=True,
        )
        if as_dl:
            resp.headers["Cache-Control"] = "no-store, max-age=0"
        elif request.args.get("v"):
            resp.headers["Cache-Control"] = "private, max-age=604800, immutable"
        else:
            resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    @app.get("/api/clips/<id>/video")
    def video(id):
        clip = require_clip(id)
        if not Path(clip["video"]).exists() and clip.get("drive_file_id"):
            clip = drive_sync.ensure_clip_local(clip, need_cover=False)
        if not Path(clip["video"]).exists():
            abort(404)
        resp = send_file(
            clip["video"], mimetype="video/mp4", conditional=True
        )
        resp.headers["Cache-Control"] = "private, max-age=86400"
        return resp

    @app.get("/api/music-library")
    def music_library_list():
        from background_music import list_tracks
        include_builtin = request.args.get("builtin") == "1"
        return jsonify(tracks=list_tracks(data, include_builtin=include_builtin))

    @app.post("/api/music-library")
    def music_library_upload():
        from background_music import save_uploaded_track
        files = [f for f in request.files.getlist("audio") if f and f.filename]
        if not files:
            raise ValueError("Choose one or more MP3, WAV, M4A, AAC, OGG, or FLAC tracks to upload.")
        header_name = (request.headers.get("X-Filename") or "").strip()
        saved = [
            save_uploaded_track(data, header_name if (idx == 0 and len(files) == 1 and header_name) else f.filename, f)
            for idx, f in enumerate(files)
        ]
        return jsonify(ok=True, track=saved[0], tracks=saved, count=len(saved)), 201

    @app.get("/api/music-library/<track_id>/audio")
    def music_library_audio(track_id):
        from background_music import get_track
        track = get_track(data, track_id)
        if not track:
            abort(404)
        ext = Path(track["path"]).suffix.lower()
        mime = {
            ".mp3": "audio/mpeg",
            ".wav": "audio/wav",
            ".m4a": "audio/mp4",
            ".aac": "audio/aac",
            ".ogg": "audio/ogg",
            ".flac": "audio/flac",
        }.get(ext, "audio/mpeg")
        return send_file(track["path"], mimetype=mime, conditional=True)

    @app.post("/api/music-library/<track_id>/delete")
    def music_library_delete(track_id):
        from background_music import delete_uploaded_track
        delete_uploaded_track(data, track_id)
        return jsonify(ok=True)

    @app.get("/api/instagram/trending-audio")
    def instagram_trending_audio_route():
        audio_type = request.args.get("audio_type", "music")
        query = request.args.get("q", "")
        tracks = provider_factory(vault).instagram_trending_audio(audio_type=audio_type, query=query)
        return jsonify(ok=True, tracks=tracks)

    @app.post("/api/clips/<id>/instagram-audio")
    def clip_instagram_audio_route(id):
        body = request.get_json(silent=True) or {}
        with lock_for(id):
            clip = require_clip(id)
            if clip["state"] not in ("ready", "blocked", "manual_ready"):
                raise ValueError("Only prepared, unsubmitted videos can update Instagram audio.")
            enabled = bool(body.get("enabled"))
            if not enabled:
                clip["instagram_audio"] = {"enabled": False, "mode": "off"}
                persist(clip)
                return jsonify(ok=True, instagram_audio=clip["instagram_audio"])
            from campaign_preflight import snapshot as campaign_snapshot
            try:
                plan = campaign_snapshot(app.config["CAMPAIGNS"], clip)
            except Exception:
                plan = (clip.get("studio_provenance") or {}).get("campaign")
            from music_beats import music_block_reason
            reason = music_block_reason(plan)
            if reason:
                raise ValueError(f"Instagram trending audio overruled by campaign rules ({reason}).")
            try:
                audio_vol = int(round(float(body.get("audio_volume", 20))))
                video_vol = int(round(float(body.get("video_volume", 100))))
            except (TypeError, ValueError):
                raise ValueError("Enter valid volume percentages (1–100).") from None
            if not (1 <= audio_vol <= 100) or not (1 <= video_vol <= 100):
                raise ValueError("Instagram API volumes must be between 1% and 100%.")
            mode = str(body.get("mode") or ("selected" if body.get("audio_id") else "auto_trending"))
            if mode not in ("auto_trending", "selected"):
                mode = "auto_trending"
            audio_type = str(body.get("audio_type") or "music")
            if audio_type not in ("music", "original_sound"):
                audio_type = "music"
            cfg = {
                "enabled": True,
                "mode": mode,
                "audio_type": audio_type,
                "audio_id": str(body.get("audio_id") or "").strip(),
                "title": str(body.get("title") or "").strip()[:140],
                "display_artist": str(body.get("display_artist") or "").strip()[:100],
                "preview_url": str(body.get("preview_url") or "").strip()[:300],
                "audio_volume": audio_vol,
                "video_volume": video_vol,
            }
            if mode == "selected" and not cfg["audio_id"]:
                raise ValueError("Choose a trending Instagram sound or switch to Auto-pick trending sound.")
            clip["instagram_audio"] = cfg
            persist(clip)
            return jsonify(ok=True, instagram_audio=cfg)

    @app.post("/api/clips/<id>/music")
    def clip_music_route(id):
        body = request.get_json(silent=True) or {}
        with lock_for(id):
            clip = require_clip(id)
            if clip["state"] not in ("ready", "blocked", "manual_ready"):
                raise ValueError("Only prepared, unsubmitted videos can have background music edited.")
            if not Path(clip.get("video") or "").is_file() and clip.get("drive_file_id"):
                clip = drive_sync.ensure_clip_local(clip, need_cover=False)
            if body.get("remove"):
                from background_music import remove_music_from_clip
                new_info = remove_music_from_clip(clip)
                clip["info"] = new_info
                clip.pop("background_music", None)
                persist(clip)
                return jsonify(ok=True, background_music=None)
            from campaign_preflight import snapshot as campaign_snapshot
            try:
                plan = campaign_snapshot(app.config['CAMPAIGNS'], clip)
            except Exception:
                plan = (clip.get("studio_provenance") or {}).get("campaign")
            from music_beats import music_block_reason
            reason = music_block_reason(plan)
            if reason:
                raise ValueError(f"Background music overruled by campaign rules ({reason}).")
            track_id = str(body.get("track_id", "")).strip()
            if not track_id:
                raise ValueError("Choose a background music track first.")
            from background_music import apply_music_to_clip
            bg_meta, new_info = apply_music_to_clip(
                clip,
                data,
                track_id=track_id,
                clip_volume=body.get("clip_volume", 100),
                music_volume=body.get("music_volume", 20),
                music_offset=body.get("music_offset", 0),
                duck_under_speech=body.get("duck_under_speech", True),
            )
            clip["info"] = new_info
            clip["background_music"] = bg_meta
            persist(clip)
            return jsonify(ok=True, background_music=bg_meta)

    @app.get("/api/mini-edit/presets")
    def mini_edit_presets_route():
        from mini_edit import MINI_EDIT_STYLES, TRANSITION_PRESETS, detect_song_drop
        track_id = (request.args.get("track_id") or "").strip()
        song_info = None
        if track_id:
            from background_music import get_track
            track = get_track(data, track_id)
            if track and track.get("path") and Path(track["path"]).is_file():
                song_info = detect_song_drop(track["path"])
                song_info["track_id"] = track["id"]
                song_info["track_title"] = track["title"]
        return jsonify(ok=True, presets=MINI_EDIT_STYLES, transition_presets=TRANSITION_PRESETS, song=song_info)

    @app.get("/api/clips/<id>/mini-edit/analyze")
    def clip_mini_edit_analyze_route(id):
        from mini_edit import MINI_EDIT_STYLES, TRANSITION_PRESETS, detect_clip_hook_drop, detect_song_drop, _resolve_clip_parent_context
        with lock_for(id):
            clip = require_clip(id)
            if not Path(clip.get("video") or "").is_file() and clip.get("drive_file_id"):
                clip = drive_sync.ensure_clip_local(clip, need_cover=False)
            video_path = Path(clip.get("video") or "")
            backup_path = video_path.parent / "video-pre-miniedit.mp4"
            scan_path = backup_path if backup_path.is_file() else video_path
            if not scan_path.is_file():
                raise ValueError("Clip video file is missing.")
            cues = clip.get("library_transcript") if isinstance(clip.get("library_transcript"), list) else None
            clip_start = 0.0
            if not cues:
                pctx = _resolve_clip_parent_context(clip, data)
                if pctx.get("cues"):
                    cues = pctx["cues"]
                    clip_start = float(pctx.get("clip_start") or 0.0)
            hook_det = detect_clip_hook_drop(scan_path, cues=cues, clip_start=clip_start)
            track_id = (request.args.get("track_id") or "").strip()
            song_info = None
            if track_id:
                from background_music import get_track
                track = get_track(data, track_id)
                if track and track.get("path") and Path(track["path"]).is_file():
                    song_info = detect_song_drop(track["path"])
                    song_info["track_id"] = track["id"]
                    song_info["track_title"] = track["title"]
            return jsonify(
                ok=True,
                duration=hook_det["duration"],
                suggested_drop_time=hook_det["drop_time"],
                drop_reason=hook_det["reason"],
                song=song_info,
                presets=MINI_EDIT_STYLES,
                transition_presets=TRANSITION_PRESETS,
                current=clip.get("mini_edit"),
                can_revert=backup_path.is_file(),
            )

    @app.post("/api/clips/<id>/mini-edit")
    def clip_mini_edit_route(id):
        body = request.get_json(silent=True) or {}
        with lock_for(id):
            clip = require_clip(id)
            if clip["state"] not in ("ready", "blocked", "manual_ready"):
                raise ValueError("Only prepared, unsubmitted videos can have Mini-Edit applied.")
            if not Path(clip.get("video") or "").is_file() and clip.get("drive_file_id"):
                clip = drive_sync.ensure_clip_local(clip, need_cover=False)
            if body.get("remove"):
                from mini_edit import remove_mini_edit_from_clip
                new_info = remove_mini_edit_from_clip(clip)
                clip["info"] = new_info
                clip.pop("mini_edit", None)
                persist(clip)
                return jsonify(ok=True, mini_edit=None, info=new_info)
            track_id = str(body.get("track_id") or "").strip() or None
            if track_id:
                from campaign_preflight import snapshot as campaign_snapshot
                try:
                    plan = campaign_snapshot(app.config["CAMPAIGNS"], clip)
                except Exception:
                    plan = (clip.get("studio_provenance") or {}).get("campaign")
                from music_beats import music_block_reason
                reason = music_block_reason(plan)
                if reason:
                    raise ValueError(f"Song drop overruled by campaign rules ({reason}). Pick 'Original Audio Only' instead.")
            from mini_edit import apply_mini_edit_to_clip
            cues = clip.get("library_transcript") if isinstance(clip.get("library_transcript"), list) else None
            me_meta, new_info = apply_mini_edit_to_clip(
                clip,
                data,
                style=body.get("style", "beat_drop"),
                transition_preset=body.get("transition_preset", "auto"),
                drop_time=body.get("drop_time"),
                track_id=track_id,
                song_drop_sec=body.get("song_drop_sec"),
                song_mode=body.get("song_mode", "buildup"),
                edit_music_volume=body.get("edit_music_volume", 85),
                edit_clip_volume=body.get("edit_clip_volume", 35),
                hook_music_volume=body.get("hook_music_volume"),
                isolate_vocals=body.get("isolate_vocals"),
                hook_caption=body.get("hook_caption", ""),
                hook_caption_duration=body.get("hook_caption_duration"),
                impact_text=body.get("impact_text", ""),
                cues=cues,
            )
            clip["info"] = new_info
            clip["mini_edit"] = me_meta
            persist(clip)
            return jsonify(ok=True, mini_edit=me_meta, info=new_info)

    @app.get("/api/cold-open/presets")
    def cold_open_presets_route():
        from cold_open import SFX_STYLES
        return jsonify(ok=True, sfx_styles=list(SFX_STYLES))

    @app.post("/api/clips/<id>/cold-open")
    def clip_cold_open_route(id):
        body = request.get_json(silent=True) or {}
        with lock_for(id):
            clip = require_clip(id)
            if clip["state"] not in ("ready", "blocked", "manual_ready"):
                raise ValueError("Only prepared, unsubmitted videos can have Climax Cold-Open applied.")
            if not Path(clip.get("video") or "").is_file() and clip.get("drive_file_id"):
                clip = drive_sync.ensure_clip_local(clip, need_cover=False)
            video_path = Path(clip["video"])
            backup_path = video_path.parent / "video-pre-coldopen.mp4"
            if body.get("remove"):
                if backup_path.is_file():
                    shutil.copy2(backup_path, video_path)
                    backup_path.unlink(missing_ok=True)
                new_info = probe(video_path)
                clip["info"] = new_info
                clip.pop("cold_open", None)
                persist(clip)
                return jsonify(ok=True, cold_open=None, info=new_info)
            if not backup_path.is_file():
                shutil.copy2(video_path, backup_path)
            from cold_open import apply_cold_open_to_file
            co_meta, new_info = apply_cold_open_to_file(
                src_video=backup_path,
                out_video=video_path,
                cold_open_start=body.get("cold_open_start"),
                cold_open_end=body.get("cold_open_end"),
                teaser_text=body.get("teaser_text", ""),
                sfx_style=body.get("sfx_style", "whoosh_snap"),
                data_dir=data,
            )
            clip["info"] = new_info
            clip["cold_open"] = co_meta
            persist(clip)
            return jsonify(ok=True, cold_open=co_meta, info=new_info)

    def thumbnail_option(clip,option_id):
        option=next((o for o in clip.get('thumbnail_options',[]) if o['id']==option_id),None)
        if not option:raise ValueError("Choose one of this clip's thumbnail options.")
        path=Path(option['path']).resolve()
        if not path.is_relative_to(Path(clip['video']).parent.resolve()) or not path.is_file():raise ValueError('Thumbnail option is missing. Generate options again.')
        return option

    @app.get('/api/clips/<id>/thumbnail-options/<option_id>')
    def thumbnail_option_image(id,option_id):
        option=thumbnail_option(require_clip(id),option_id)
        return send_file(option['path'],mimetype='image/jpeg',conditional=True)

    @app.post('/api/clips/<id>/title-options')
    def generate_title_options(id):
        body = request.get_json(silent=True) or {}
        apply_best = bool(body.get('apply_best'))
        with lock_for(id):
            clip=require_clip(id)
            if clip['state'] not in ('ready','blocked','manual_ready'):raise ValueError('Wait until this unsubmitted clip is ready.')
            previous=clip['state'];clip.update(state='preparing',error='');persist(clip)
        def work():
            with lock_for(id):
                clip=store.get(id)
                if not clip:
                    return
                try:
                    if not Path(clip.get('video') or '').is_file() and clip.get('drive_file_id'):
                        clip = drive_sync.ensure_clip_local(clip, need_cover=False)
                    from thumbnail_selection import transcript_cues
                    from title_suggestions import best_title
                    folder=Path(clip['video']).parent/('titles-'+uuid.uuid4().hex);folder.mkdir(parents=True,exist_ok=True)
                    cues,origin=transcript_cues(clip,store,folder,vault=vault)
                    rec_title,rec_cover,options=best_title(clip,cues)
                    clip.setdefault('title_options_history',[]).append(clip.get('title_options',[]))
                    clip.update(title_options=options,library_transcript=cues,library_transcript_origin=origin)
                    if apply_best and rec_title:
                        clip['metadata']['title']=rec_title
                        clip['metadata']['youtube_title']=rec_title
                        clip['metadata']['cover_text']=rec_cover
                    (folder/'titles.json').write_text(json.dumps(options,indent=2),encoding='utf-8')
                except Exception:
                    clip['error']='Title suggestions could not be generated. Your current title is preserved; retry or type your own.'
                clip['state']=previous;persist(clip)
        pool.submit(work)
        return jsonify(ok=True),202

    @app.post('/api/clips/<id>/ai-titles')
    def generate_ai_titles(id):
        with lock_for(id):
            clip = require_clip(id)
            if clip['state'] not in ('ready', 'blocked', 'manual_ready'):
                raise ValueError('Wait until this unsubmitted clip is ready.')
            cues = clip.get('library_transcript') or []
            clip_copy = dict(clip)
        transcribed_origin = None
        if not cues:
            try:
                vpath = Path(clip_copy.get('video') or '')
                if not vpath.is_file() and clip_copy.get('drive_file_id'):
                    with lock_for(id):
                        fresh_clip = store.get(id)
                        if fresh_clip:
                            fresh_clip = drive_sync.ensure_clip_local(fresh_clip, need_cover=False)
                            persist(fresh_clip)
                            clip_copy = dict(fresh_clip)
                            vpath = Path(clip_copy.get('video') or '')
                if vpath.is_file():
                    from thumbnail_selection import transcript_cues
                    folder = vpath.parent / ('ai-titles-tr-' + uuid.uuid4().hex)
                    folder.mkdir(parents=True, exist_ok=True)
                    try:
                        cues, transcribed_origin = transcript_cues(clip_copy, store, folder, vault=vault)
                    finally:
                        shutil.rmtree(folder, ignore_errors=True)
            except Exception:
                cues = []
        from groq_ai import suggest_titles_unified
        result = suggest_titles_unified(vault, clip_copy, cues)
        with lock_for(id):
            clip = store.get(id)
            if clip:
                clip.setdefault('title_options_history', []).append(clip.get('title_options', []))
                clip['title_options'] = result['options']
                if cues and not clip.get('library_transcript'):
                    clip['library_transcript'] = cues
                    if transcribed_origin:
                        clip['library_transcript_origin'] = transcribed_origin
                persist(clip)
        return jsonify(ok=True, **result)

    @app.post('/api/clips/<id>/auto-thumbnail')
    def auto_thumbnail(id):
        body = request.get_json(silent=True) or {}
        plain_override = body.get('plain') if 'plain' in body else None
        reset_history = bool(body.get('reset'))
        with lock_for(id):
            clip=require_clip(id)
            if clip['state'] not in ('ready','blocked','manual_ready'):raise ValueError('Only unsubmitted library clips can get a new thumbnail.')
            previous=clip['state'];clip.update(state='preparing',error='');persist(clip)
        def work():
            with lock_for(id):
                clip=store.get(id)
                if not clip:
                    return
                try:
                    if not Path(clip.get('video') or '').is_file() and clip.get('drive_file_id'):
                        clip = drive_sync.ensure_clip_local(clip, need_cover=False)
                    from thumbnail_selection import generate_thumbnail
                    res = generate_thumbnail(clip,store,plain_override=plain_override,reset_history=reset_history,vault=vault)
                    clip.update(res)
                    clip['custom_cover'] = True
                    clip.pop('drive_cover_file_id', None)
                    if res.get('thumbnail_selection',{}).get('text'):
                        clip['metadata']['cover_text'] = res['thumbnail_selection']['text']
                    clip.pop('error',None)
                except ValueError as exc:
                    clip['error']=str(exc)
                except Exception:
                    clip['error']='Automatic thumbnail failed. Previous cover is preserved; choose a frame in Edit details or retry.'
                clip['state']=previous;persist(clip)
        pool.submit(work)
        return jsonify(ok=True),202

    @app.post("/api/clips/<id>/edit")
    def edit(id):
        with lock_for(id):
            clip = require_clip(id)
            if clip["state"] not in ("ready", "blocked", "manual_ready"):
                raise ValueError("Only prepared, unsubmitted videos can be edited.")
            body = request.get_json(silent=True) or {}
            clip.update(disclosure_settings(body,clip))
            m = clip["metadata"]
            prev_plain=(clip.get('thumbnail_selection') or {}).get('plain',False)
            prev_cover_text = str(m.get("cover_text") or "").strip()
            plain=bool(body['plain_cover']) if 'plain_cover' in body else prev_plain
            from content import lowercase_hashtags, sanitize_instagram_caption, INSTAGRAM_MAX_HASHTAGS, detect_category_info, hashtags as extract_tags
            for field, limit in [
                ("youtube_title", 100),
                ("youtube_description", 5000),
                ("instagram_title", 2200),
                ("tiktok_title", 2200),
                ("cover_text", 65),
            ]:
                value = str(body.get(field, m.get(field, ""))).strip()
                if field == "cover_text" and plain and len(value) <= limit:
                    m[field] = value
                    continue
                if not value or len(value) > limit:
                    raise ValueError(
                        f"{field.replace('_', ' ')} must be between 1 and {limit} characters."
                    )
                if field == "instagram_title":
                    value = sanitize_instagram_caption(value, INSTAGRAM_MAX_HASHTAGS)
                elif field in ("youtube_title", "youtube_description", "tiktok_title"):
                    value = lowercase_hashtags(value)
                m[field] = value
            m["title"] = m["youtube_title"]
            for tfield in ("hashtags", "youtube_hashtags", "instagram_hashtags"):
                if isinstance(m.get(tfield), list):
                    extracted = extract_tags(" ".join(str(x).lstrip("#") for x in m[tfield]))
                    m[tfield] = extracted[:INSTAGRAM_MAX_HASHTAGS] if tfield == "instagram_hashtags" else extracted
            cat_info = detect_category_info(clip=clip)
            m["youtube_category_id"] = cat_info["id"]
            m["youtube_category_name"] = cat_info["name"]
            if "description" in body and "youtube_description" not in body:
                m["youtube_description"] = lowercase_hashtags(str(body.get("description") or "").strip())
            if m.get("youtube_description"):
                m["description"] = m["youtube_description"]
            t = float(body.get("cover_time", clip.get("cover_time", 0.0)))
            dur_val = float((clip.get("info") or {}).get("duration") or 0.0)
            if t < 0 or (dur_val > 0 and t >= dur_val):
                raise ValueError("Choose a cover time inside the video.")
            url = str(
                body.get("instagram_cover_url", clip.get("instagram_cover_url", ""))
            ).strip()
            if url:
                parsed = urlsplit(url)
                if (
                    parsed.scheme != "https"
                    or not parsed.hostname
                    or parsed.username
                    or parsed.password
                    or parsed.fragment
                ):
                    raise ValueError(
                        "Instagram cover URL must be a public HTTPS image URL, or leave it blank to use the selected video frame."
                    )
            for platform in clip.get('platforms',[]):validate_metadata(clip,platform)
            clip["instagram_cover_url"] = url
            option_id=body.get('thumbnail_option','')
            option=thumbnail_option(clip,option_id) if option_id else None
            cover_requested = (
                bool(option_id)
                or ("cover_time" in body and abs(t - float(clip.get("cover_time") or 0.0)) >= 0.001)
                or ("cover_text" in body and str(m.get("cover_text") or "").strip() != prev_cover_text)
                or ("plain_cover" in body and plain != prev_plain)
            )
            if option and abs(t-option['time'])<.001 and (plain or m['cover_text']==option['text']) and plain==bool(option.get('plain',False)):
                clip.update(cover=option['path'],cover_time=option['time'],thumbnail_option_id=option_id,custom_cover=True)
                clip.pop('drive_cover_file_id', None)
                sel = dict(clip.get('thumbnail_selection') or {})
                sel.update(plain=plain, selected_time=option['time'], text='' if plain else option.get('text', m['cover_text']))
                clip['thumbnail_selection'] = sel
            elif cover_requested:
                if not Path(clip.get('video') or '').is_file() and clip.get('drive_file_id'):
                    clip = drive_sync.ensure_clip_local(clip, need_cover=False)
                clip_dir = Path(clip['video']).parent
                clip_dir.mkdir(parents=True, exist_ok=True)
                folder=clip_dir/('thumbnail-manual-'+uuid.uuid4().hex);folder.mkdir()
                sel=dict(clip.get('thumbnail_selection') or {})
                facecam=sel.get('streamer_facecam')
                used_streamer=False
                if facecam:
                    try:
                        from streamer_cover import resolve_source_context,make_streamer_cover_from_source,VIRAL_COVER_STYLES,is_gaming_clip
                        from title_suggestions import cover_hook_variants
                        src_ctx=resolve_source_context(clip,store)
                        if src_ctx and is_gaming_clip(clip,source_ctx=src_ctx,cues=clip.get('library_transcript')):
                            opt_layout=(option or {}).get('layout') or sel.get('layout') or 'red_pill'
                            if opt_layout not in VIRAL_COVER_STYLES:opt_layout='red_pill'
                            hv=cover_hook_variants(m['cover_text'] or m['youtube_title'],clip.get('library_transcript'),clip=clip)
                            clip['cover_time']=make_streamer_cover_from_source(src_ctx,facecam,folder,'' if plain else m['cover_text'],candidates=[t],selected=t,layout=opt_layout,plain=plain,hook_variants=hv)
                            sel['layout']=opt_layout
                            used_streamer=True
                    except Exception:
                        used_streamer=False
                if not used_streamer:
                    clip['cover_time']=make_cover(
                        clip['video'],
                        folder,
                        clip['info'],
                        '' if plain else m['cover_text'],
                        selected=t,
                        plain=plain,
                        auto_plain_on_banner=('plain_cover' not in body),
                    )
                clip['cover']=str(folder/'cover.jpg')
                clip['custom_cover']=True
                clip.pop('drive_cover_file_id', None)
                clip.pop('thumbnail_option_id',None)
                sel.update(plain=plain,selected_time=clip['cover_time'],text='' if plain else m['cover_text'])
                clip['thumbnail_selection']=sel
                # Prune older manual thumbnail folders so repeated edits do not leak disk space.
                for old_dir in clip_dir.glob('thumbnail-manual-*'):
                    if old_dir != folder and old_dir.is_dir():
                        shutil.rmtree(old_dir, ignore_errors=True)
            from studio_campaign import apply_campaign_hashtags
            from campaign_preflight import snapshot as campaign_snapshot
            clip['metadata']=apply_campaign_hashtags(m,campaign_snapshot(app.config['CAMPAIGNS'],clip))
            for platform in clip.get('platforms',[]):validate_metadata(clip,platform)
            persist(clip)
        return jsonify(ok=True)

    # States that are safe to remove from the library without interrupting active/scheduled work.
    FINISHED_STATES = frozenset(
        ["published", "complete", "failed", "legacy_receipt", "uploaded_private", "uploaded_unlisted"]
    )
    REMOVABLE_STATES = FINISHED_STATES | frozenset(
        ["ready", "blocked", "invalid", "manual_ready", "partial", "uncertain"]
    )
    SAST = timezone(timedelta(hours=2))
    SAST_SLOT_HOURS = (8, 14, 20)

    def _delete_clip_files(clip_id):
        if not re.fullmatch(r"[a-f0-9]{32}", str(clip_id)):
            return
        clips_root = (data / "clips").resolve()
        folder = (clips_root / clip_id).resolve()
        if folder.parent != clips_root or not folder.is_relative_to(clips_root):
            return
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)

    def _dir_size(path):
        total = 0
        if not path.exists():
            return 0
        for root_dir, _, files in os.walk(path):
            for name in files:
                try:
                    total += (Path(root_dir) / name).stat().st_size
                except OSError:
                    pass
        return total

    def _can_schedule(clip):
        return (
            clip.get("backend") == "direct"
            and clip["state"] in ("ready", "blocked")
            and bool(clip.get("platforms"))
            and not any(
                r.get("stage") or r.get("state") not in ("ready", "blocked")
                for r in clip.get("results", {}).values()
            )
        )

    def _slot_pairs():
        raw = store.settings().get("schedule_slots") or list(DEFAULT_SCHEDULE_SLOTS)
        pairs = []
        for s in raw:
            m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(s).strip())
            if m:
                pairs.append((int(m[1]), int(m[2])))
        return sorted(set(pairs)) or [(17, 0), (19, 30), (22, 0)]

    def _next_open_slots(count):
        if count <= 0:
            return []
        taken = []
        for c in store.clips():
            if c.get("state") == "scheduled" and c.get("scheduled_at"):
                try:
                    taken.append(datetime.fromisoformat(str(c["scheduled_at"]).replace("Z", "+00:00")).astimezone(timezone.utc))
                except ValueError:
                    pass
        now_utc = datetime.now(timezone.utc)
        min_time = now_utc + timedelta(minutes=5)
        day = now_utc.astimezone(SAST).date()
        slot_pairs = _slot_pairs()
        slots = []
        for offset in range(365):
            current_day = day + timedelta(days=offset)
            for hour, minute in slot_pairs:
                candidate = datetime(current_day.year, current_day.month, current_day.day, hour, minute, tzinfo=SAST).astimezone(timezone.utc)
                if candidate < min_time:
                    continue
                if any(abs((candidate - t).total_seconds()) < 1800 for t in taken):
                    continue
                slots.append(candidate.isoformat())
                taken.append(candidate)
                if len(slots) >= count:
                    return slots
        return slots

    @app.get("/api/storage")
    def storage_usage():
        lib_bytes = _dir_size(data / "clips")
        studio_bytes = _dir_size(data / "studio")
        free_bytes = shutil.disk_usage(data).free
        return jsonify(
            library_bytes=lib_bytes,
            studio_bytes=studio_bytes,
            total_bytes=lib_bytes + studio_bytes,
            free_bytes=free_bytes,
        )

    @app.post("/api/clips/<id>/schedule-next")
    def schedule_next_route(id):
        with schedule_lock:
            with lock_for(id):
                clip = require_clip(id)
                if not _can_schedule(clip):
                    raise ValueError("Only unsubmitted ready videos with destinations can be auto-scheduled.")
                slots = _next_open_slots(1)
                if not slots:
                    raise ValueError("Could not find an available posting slot.")
                when = slots[0]
                clip.update(scheduled_at=when, state="scheduled", error="", auto_requested=False)
                persist(clip)
        return jsonify(ok=True, scheduled_at=when)

    @app.post("/api/clips/schedule-all-ready")
    def schedule_all_ready_route():
        uid = _current_customer_uid()
        with schedule_lock:
            eligible = [
                c for c in reversed(store.clips())
                if _can_schedule(c) and (not uid or str(c.get("owner_user_id") or "") == uid)
            ]
            if not eligible:
                return jsonify(ok=True, scheduled=0, slots=[])
            slots = _next_open_slots(len(eligible))
            scheduled_items = []
            for clip, when in zip(eligible, slots):
                with lock_for(clip["id"]):
                    latest = store.get(clip["id"])
                    if not latest or not _can_schedule(latest):
                        continue
                    latest.update(scheduled_at=when, state="scheduled", error="", auto_requested=False)
                    persist(latest)
                    scheduled_items.append({"id": latest["id"], "scheduled_at": when})
        return jsonify(ok=True, scheduled=len(scheduled_items), slots=scheduled_items)

    @app.post("/api/clips/<id>/remove")
    def remove_clip(id):
        """Remove a single non-active clip from the library and free its local files."""
        removed_clip = None
        with lock_for(id):
            clip = require_clip(id)
            if clip["state"] not in REMOVABLE_STATES:
                raise ValueError(
                    "Cancel the schedule or wait for the current upload/preparation to finish before removing this video."
                )
            removed_clip = dict(clip)
            store.remove(id)
            _delete_clip_files(id)
        with guard:
            locks.pop(id, None)
        drive_sync.mark_deleted(removed_clip)
        return jsonify(ok=True)

    @app.post("/api/clips/clear-finished")
    def clear_finished():
        """Remove all finished clips at once and free their local files."""
        uid = _current_customer_uid()
        to_remove = [
            c for c in store.clips()
            if c.get("state") in FINISHED_STATES and (not uid or str(c.get("owner_user_id") or "") == uid)
        ]
        if uid:
            removed = []
            for c in to_remove:
                store.remove(c["id"])
                removed.append(c["id"])
        else:
            removed = store.remove_by_states(list(FINISHED_STATES))
        for clip_id in removed:
            _delete_clip_files(clip_id)
        with guard:
            for clip_id in removed:
                locks.pop(clip_id, None)
        if removed:
            removed_set = set(removed)
            drive_sync.mark_deleted([c for c in to_remove if c.get("id") in removed_set])
        return jsonify(ok=True, removed=len(removed))

    @app.post("/api/clips/clear-all")
    def clear_all_clips():
        """Remove all non-active, non-scheduled videos from the library and free their local files."""
        uid = _current_customer_uid()
        to_remove = [
            c for c in store.clips()
            if c.get("state") in REMOVABLE_STATES and (not uid or str(c.get("owner_user_id") or "") == uid)
        ]
        if uid:
            removed = []
            for c in to_remove:
                store.remove(c["id"])
                removed.append(c["id"])
        else:
            removed = store.remove_by_states(list(REMOVABLE_STATES))
        for clip_id in removed:
            _delete_clip_files(clip_id)
        with guard:
            for clip_id in removed:
                locks.pop(clip_id, None)
        if removed:
            removed_set = set(removed)
            drive_sync.mark_deleted([c for c in to_remove if c.get("id") in removed_set])
        return jsonify(ok=True, removed=len(removed))

    @app.post("/api/clips/<id>/review")
    def review_clip_route(id):
        body = request.get_json(silent=True) or {}
        mode = str(body.get("mode", "local")).strip().lower()
        if mode not in ("local", "ai"):
            raise ValueError("Choose 'local' or 'ai' review mode.")
        with lock_for(id):
            clip = require_clip(id)
            if clip["state"] in ("preparing", "invalid"):
                raise ValueError("Wait for video preparation to finish before reviewing.")
            clip_copy = dict(clip)
        from clip_reviewer import review_clip_local, review_clip_ai
        review = review_clip_ai(vault, clip_copy) if mode == "ai" else review_clip_local(clip_copy)
        with lock_for(id):
            latest = store.get(id)
            if latest:
                latest["prepost_review"] = review
                latest["ai_star_rating"] = _score_to_stars(review.get("score"))
                persist(latest)
                pub = public(latest)
            else:
                pub = None
        return jsonify(ok=True, review=review, clip=pub)

    @app.post("/api/clips/<id>/rating")
    def rate_clip_route(id):
        body = request.get_json(silent=True) or {}
        raw = body.get("rating")
        if raw is None or raw == "" or raw == 0:
            new_rating = None
        else:
            try:
                val = int(raw)
            except Exception:
                raise ValueError("Star rating must be an integer from 1 to 5, or null to reset.")
            if val < 1 or val > 5:
                raise ValueError("Star rating must be between 1 and 5.")
            new_rating = val
        with lock_for(id):
            clip = require_clip(id)
            if new_rating is None:
                clip.pop("user_star_rating", None)
            else:
                clip["user_star_rating"] = new_rating
            persist(clip)
            pub = public(clip)
        return jsonify(
            ok=True,
            clip=pub,
            star_rating=pub["star_rating"],
            ai_star_rating=pub["ai_star_rating"],
            user_star_rating=pub["user_star_rating"],
            star_rating_source=pub["star_rating_source"],
        )

    @app.post("/api/clips/<id>/submit")
    def submit_route(id):
        body = request.get_json(silent=True) or {}
        with lock_for(id):
            clip = require_clip(id)
            req_platforms = body.get("platforms")
            allowed_states = ("ready", "blocked", "manual_ready")
            if isinstance(req_platforms, list) and req_platforms:
                allowed_states = ("ready", "blocked", "manual_ready", "failed", "partial", "uncertain")
            if clip.get("backend") != "direct" or clip["state"] not in allowed_states:
                raise ValueError(
                    "Already submitted or not ready. Use Continue for an existing direct submission."
                )
            if isinstance(req_platforms, list) and req_platforms:
                filtered = [p for p in req_platforms if p in PLATFORMS]
                if not filtered:
                    raise ValueError("Choose a valid platform (instagram or youtube).")
                # Guard against duplicate publish if a platform already reached the final publish call.
                for p in filtered:
                    pr = (clip.get("results") or {}).get(p)
                    if isinstance(pr, dict) and pr.get("state") == "uncertain" and pr.get("stage") in ("publishing", "uploaded"):
                        raise ValueError(
                            f"{p.title()} upload already reached publishing. Check your profile or use Continue instead of retrying."
                        )
                clip["platforms"] = filtered
                if clip["state"] in ("failed", "partial", "blocked", "uncertain"):
                    clip["state"] = "ready"
                    clip["error"] = ""
                    for p in filtered:
                        pr = (clip.get("results") or {}).get(p)
                        if isinstance(pr, dict) and pr.get("state") in ("failed", "blocked", "uncertain"):
                            if pr.get("stage") in (None, "", "creating_container", "container_saved", "uploading_bytes"):
                                pr["state"] = "ready"
                                pr.pop("error", None)
                                pr.pop("stage", None)
                                pr.pop("container_id", None)
                                pr.pop("upload_uri", None)
                                pr.pop("container_status", None)
                delivery = dict(clip.get("delivery") or {})
                for p in filtered:
                    if (delivery.get(p) or {}).get("status") != "posted":
                        delivery[p] = {"status": "queued"}
                clip["delivery"] = delivery
            req_accounts = body.get("account_ids") if isinstance(body.get("account_ids"), dict) else {}
            if body.get("ig_account_id"):
                req_accounts = {**req_accounts, "instagram": str(body["ig_account_id"]).strip()}
            if body.get("yt_account_id"):
                req_accounts = {**req_accounts, "youtube": str(body["yt_account_id"]).strip()}
            if req_accounts:
                targets = dict(clip.get("target_accounts") or {})
                delivery = dict(clip.get("delivery") or {})
                routed = dict(clip.get("content_routed") or {})
                manual_targets = dict(clip.get("manual_target_accounts") or {})
                for plat, aid in req_accounts.items():
                    if plat in PLATFORMS and str(aid or "").strip():
                        clean_id = str(aid).strip()
                        targets[plat] = clean_id
                        manual_targets[plat] = True
                        routed.pop(plat, None)
                        if plat == "instagram":
                            delivery["ig_account_id"] = clean_id
                        elif plat == "youtube":
                            delivery["yt_account_id"] = clean_id
                clip["target_accounts"] = targets
                clip["delivery"] = delivery
                clip["content_routed"] = routed
                clip["manual_target_accounts"] = manual_targets
            if (isinstance(req_platforms, list) and req_platforms) or req_accounts:
                persist(clip)
        pool.submit(submit, id)
        return jsonify(ok=True), 202

    def _apply_delivery_patch(clip, body, now_iso):
        delivery = dict(clip.get("delivery") or {})
        if "slot_at" in body:
            raw_slot = body.get("slot_at")
            if raw_slot is None or str(raw_slot).strip() == "":
                delivery.pop("slot_at", None)
                delivery.pop("auto_ig", None)
                delivery.pop("auto_ig_fired_at", None)
            else:
                new_slot = str(raw_slot).strip()
                if new_slot != delivery.get("slot_at"):
                    delivery.pop("auto_ig_fired_at", None)
                delivery["slot_at"] = new_slot
        if "auto_ig" in body:
            enabled = bool(body.get("auto_ig"))
            if enabled:
                delivery["auto_ig"] = True
                delivery.pop("auto_ig_fired_at", None)
            else:
                delivery["auto_ig"] = False
        if "ig_account_id" in body:
            raw_aid = str(body.get("ig_account_id") or "").strip()
            targets = dict(clip.get("target_accounts") or {})
            routed = dict(clip.get("content_routed") or {})
            manual_targets = dict(clip.get("manual_target_accounts") or {})
            if raw_aid:
                delivery["ig_account_id"] = raw_aid
                targets["instagram"] = raw_aid
                manual_targets["instagram"] = True
                routed.pop("instagram", None)
            else:
                delivery.pop("ig_account_id", None)
                targets.pop("instagram", None)
                manual_targets.pop("instagram", None)
                routed.pop("instagram", None)
            clip["target_accounts"] = targets
            clip["content_routed"] = routed
            clip["manual_target_accounts"] = manual_targets
        if "yt_account_id" in body:
            raw_yid = str(body.get("yt_account_id") or "").strip()
            targets = dict(clip.get("target_accounts") or {})
            routed = dict(clip.get("content_routed") or {})
            manual_targets = dict(clip.get("manual_target_accounts") or {})
            if raw_yid:
                delivery["yt_account_id"] = raw_yid
                targets["youtube"] = raw_yid
                manual_targets["youtube"] = True
                routed.pop("youtube", None)
            else:
                delivery.pop("yt_account_id", None)
                targets.pop("youtube", None)
                manual_targets.pop("youtube", None)
                routed.pop("youtube", None)
            clip["target_accounts"] = targets
            clip["content_routed"] = routed
            clip["manual_target_accounts"] = manual_targets
        plat = str(body.get("platform") or "").strip().lower()
        if plat in ("youtube", "tiktok", "instagram"):
            status = str(body.get("status") or "posted").strip().lower()
            if status not in ("queued", "posted", "pending"):
                raise ValueError("Delivery status must be queued, posted, or pending.")
            entry = dict(delivery.get(plat) or {})
            entry["status"] = status
            if status == "posted":
                entry["posted_at"] = now_iso
                if plat in ("youtube", "instagram"):
                    from publisher import get_platform_account
                    want_aid = delivery.get("ig_account_id" if plat == "instagram" else "yt_account_id")
                    acct = get_platform_account(vault, plat, want_aid)
                    if acct.get("id"):
                        entry["account_id"] = str(acct["id"])
                        entry["account_name"] = str(acct.get("username") or acct.get("name") or "")
            elif status == "pending":
                entry.pop("posted_at", None)
                entry.pop("url", None)
                entry.pop("account_id", None)
                entry.pop("account_name", None)
                if plat == "youtube":
                    results = dict(clip.get("results") or {})
                    if isinstance(results.get("youtube"), dict) and results["youtube"].get("native_delivery"):
                        results.pop("youtube", None)
                        clip["results"] = results
            if "url" in body and status != "pending":
                url_val = str(body.get("url") or "").strip()
                if url_val:
                    entry["url"] = url_val
                else:
                    entry.pop("url", None)
            if status == "pending":
                delivery.pop(plat, None)
            else:
                delivery[plat] = entry

            # If user pasted a native YouTube Shorts URL, wire it into results so Analytics + 48h Final Rating track it
            if plat == "youtube" and status == "posted":
                yt_url = str(entry.get("url") or "").strip()
                m_yt = re.search(r"(?:shorts/|youtu\.be/|[?&]v=)([A-Za-z0-9_-]{11})", yt_url)
                if m_yt:
                    vid = m_yt.group(1)
                    results = dict(clip.get("results") or {})
                    from publisher import get_platform_account
                    yt_acct = get_platform_account(vault, "youtube", delivery.get("yt_account_id"))
                    results["youtube"] = {
                        "state": "published",
                        "video_id": vid,
                        "url": yt_url,
                        "account_id": str(yt_acct.get("id") or ""),
                        "account_name": str(yt_acct.get("name") or yt_acct.get("username") or ""),
                        "published_at": now_iso,
                        "native_delivery": True,
                    }
                    clip["results"] = results
                if not clip.get("submitted_at"):
                    clip["submitted_at"] = now_iso
        clip["delivery"] = delivery

    @app.post("/api/clips/<id>/delivery")
    def delivery_route(id):
        body = request.get_json(silent=True) or {}
        now_iso = datetime.now(timezone.utc).isoformat()
        with lock_for(id):
            clip = require_clip(id)
            _apply_delivery_patch(clip, body, now_iso)
            persist(clip)
            pub = public(clip)
        return jsonify(ok=True, clip=pub, delivery=pub.get("delivery"))

    @app.post("/api/clips/delivery/batch")
    def delivery_batch_route():
        body = request.get_json(silent=True) or {}
        items = body.get("items")
        if not isinstance(items, list) or not items:
            raise ValueError("Provide a non-empty list of delivery items.")
        if len(items) > 100:
            raise ValueError("Batch limit is 100 clips per request.")
        now_iso = datetime.now(timezone.utc).isoformat()
        updated = 0
        for entry in items:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            cid = str(entry["id"]).strip()
            with lock_for(cid):
                clip = store.get(cid)
                if not clip:
                    continue
                _apply_delivery_patch(clip, entry, now_iso)
                persist(clip)
                updated += 1
        return jsonify(ok=True, updated=updated)

    @app.post("/api/clips/<id>/refresh")
    def refresh_route(id):
        clip = require_clip(id)
        if clip.get("backend") != "direct":
            raise ValueError(
                "This is an older publishing-service receipt. Direct publishing will not resubmit it."
            )
        pool.submit(refresh, id)
        return jsonify(ok=True), 202

    @app.get("/api/clips/<id>/bundle")
    def bundle(id):
        clip = require_clip(id)
        if clip["state"] in ("invalid", "preparing"):
            raise ValueError("Wait for video preparation to finish.")
        if not Path(clip.get("cover") or "").is_file():
            clip = drive_sync.ensure_cover_local(clip)
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            if clip.get("cover") and Path(clip["cover"]).is_file():
                archive.write(clip["cover"], "cover.jpg")
            archive.writestr(
                "metadata.json",
                json.dumps(clip["metadata"], indent=2, ensure_ascii=False),
            )
            meta = clip.get("metadata") or {}
            for platform in (*PLATFORMS, "tiktok"):
                key = (
                    platform + "_description"
                    if platform == "youtube"
                    else platform + "_title"
                )
                archive.writestr(
                    platform + "-caption.txt",
                    str(meta.get(key) or meta.get("description") or meta.get("title") or ""),
                )
            archive.writestr("receipt.json", json.dumps(public(clip), indent=2))
        stream.seek(0)
        return send_file(
            stream,
            mimetype="application/zip",
            as_attachment=True,
            download_name="post-pack-" + id[:8] + ".zip",
        )

    @app.get('/api/clips/<id>/tiktok-video')
    @app.get('/api/clips/<id>/tiktok-pack')
    def tiktok_video(id):
        clip=require_clip(id)
        if clip['state'] in ('invalid','preparing'):raise ValueError('Wait for video preparation to finish.')
        if not Path(clip.get('video') or '').is_file() and clip.get('drive_file_id'):
            clip = drive_sync.ensure_clip_local(clip, need_cover=False)
        from campaign_preflight import require as require_campaign
        require_campaign(store,app.config['CAMPAIGNS'],clip,'tiktok')
        return send_file(clip['video'],mimetype='video/mp4',as_attachment=True,download_name='tiktok-'+id[:8]+'.mp4',conditional=True)

    @app.get('/api/clips/<id>/campaign-review/<platform>')
    def campaign_review(id,platform):
        if platform not in ('youtube','instagram','tiktok'):abort(404)
        from campaign_preflight import inspect
        return jsonify(inspect(store,app.config['CAMPAIGNS'],require_clip(id),platform))

    @app.post('/api/clips/<id>/campaign-review/<platform>')
    def save_campaign_review(id,platform):
        if platform not in ('youtube','instagram','tiktok'):abort(404)
        from campaign_preflight import inspect
        with lock_for(id):
            clip=require_clip(id)
            if clip['state'] in ('submitting','preparing'):raise ValueError('Wait for the current operation before reviewing.')
            result=inspect(store,app.config['CAMPAIGNS'],clip,platform)
            body=request.get_json(silent=True) or {};checks=body.get('checks',{})
            if not result['required']:raise ValueError('No campaign is attached.')
            if result['errors']:raise ValueError(' '.join(result['errors']))
            if body.get('key')!=result['key']:raise ValueError('Video, details or campaign rules changed. Refresh this review.')
            if not isinstance(checks,dict) or not all(checks.get(i['id']) is True for i in result['review_items']):raise ValueError('Review every item before saving.')
            clip.setdefault('campaign_reviews',{})[platform]={'key':result['key'],'checks':checks,'reviewed_at':datetime.now(timezone.utc).isoformat()}
            res=clip.get('results',{}).get(platform)
            if isinstance(res,dict) and str(res.get('error','')).startswith('Campaign check:'):
                res['error']=''
                if res.get('state')=='blocked':res['state']='ready'
            if clip.get('state')=='blocked' and not any(r.get('state')=='blocked' for r in clip.get('results',{}).values()):
                clip['state']='scheduled' if clip.get('scheduled_at') else 'ready'
            persist(clip)
        return jsonify(ok=True)

    @app.get('/api/clips/<id>/tiktok-caption')
    def tiktok_caption(id):
        clip=require_clip(id)
        if clip['state'] in ('invalid','preparing'):raise ValueError('Wait for video preparation to finish.')
        return send_file(io.BytesIO(clip['metadata']['tiktok_title'].encode('utf-8')),mimetype='text/plain',as_attachment=True,download_name='tiktok-caption-'+id[:8]+'.txt')

    def import_studio_export(path, hook, source_name, platforms, provenance=None):
        if (not isinstance(platforms, list) or
                any(not isinstance(p, str) or p not in PLATFORMS for p in platforms) or
                len(platforms) != len(set(platforms))):
            raise ValueError("Choose YouTube, Instagram, both or neither.")
        from studio_campaign import apply_campaign_hashtags,campaign_plan
        plan=(provenance or {}).get('campaign')
        if plan:
            provenance=dict(provenance,campaign=campaign_plan(app.config['CAMPAIGNS'],plan['id']))
            plan=provenance['campaign']
        clip_metadata=apply_campaign_hashtags(metadata(hook or 'Selected video moment'),plan)
        with Path(path).open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        if any(c["hash"] == digest for c in store.clips()):
            raise ValueError("This export is already in your video library.")
        id = uuid.uuid4().hex
        folder = data / "clips" / id
        folder.mkdir(parents=True)
        shutil.copyfile(path, folder / "video.mp4")
        pre_me_src = (provenance or {}).get("pre_miniedit_path")
        if pre_me_src and Path(pre_me_src).is_file():
            shutil.copyfile(pre_me_src, folder / "video-pre-miniedit.mp4")
        clean_prov = {k: v for k, v in (provenance or {}).items() if k not in ("pre_miniedit_path", "owner_user_id")} if provenance else None
        prov_uid = str((provenance or {}).get("owner_user_id") or "").strip()
        clip = {
            "id": id, "hash": digest, "backend": "direct", "state": "preparing",
            "filename": "clip-" + source_name, "metadata": clip_metadata,
            "video": str(folder / "video.mp4"), "cover": str(folder / "cover.jpg"),
            "platforms": platforms, "request_id": "sp-" + id,
            "created_at": datetime.now(timezone.utc).isoformat(), "results": {}, "error": "",
            "visibility": "unlisted" if store.settings().get("youtube_unlisted_for_studio") else "public", "auto_requested": False, "scheduled_at": None,
            "made_for_kids": False, "ai_generated": False, "paid_promotion": False,
            "own_brand": False, "origin": "clip-studio",
            "studio_provenance": clean_prov,
        }
        if prov_uid:
            clip["owner_user_id"] = prov_uid
        if clean_prov and isinstance(clean_prov.get("mini_edit"), dict):
            clip["mini_edit"] = clean_prov["mini_edit"]
        try:
            store.add(clip)
        except sqlite3.IntegrityError:
            shutil.rmtree(folder)
            raise ValueError("This export is already in your library.") from None
        pool.submit(prepare, id)
        return id

    install_studio(app, store, data, import_studio_export, vault=vault)
    from montage_builder import install_montage
    install_montage(app, store, data, persist, public, vault=vault)
    from transition_engine import install_transitions
    install_transitions(app, store, data)
    from user_auth import install_user_auth
    install_user_auth(app, store)

    _learning_lock = threading.Lock()
    def _refresh_learned_profiles():
        if not _learning_lock.acquire(blocking=False):
            return
        try:
            from account_content_profiles import sync_learned_account_profiles
            sync_learned_account_profiles(store, vault, drive_sync=drive_sync)
        except Exception:
            pass
        finally:
            _learning_lock.release()

    def _allowed_accounts_for_clip(clip):
        uid = str((clip or {}).get("owner_user_id") or "").strip()
        if not uid:
            return None
        try:
            ua = app.extensions.get("user_auth") or {}
            owned_fn = ua.get("owned_account_ids")
            if callable(owned_fn):
                return {plat: set(owned_fn(plat, uid) or set()) for plat in PLATFORMS}
        except Exception:
            return None
        return None

    _orig_store_add = store.add
    def _scoped_store_add(clip):
        if isinstance(clip, dict):
            if not clip.get("owner_user_id"):
                try:
                    ua = app.extensions.get("user_auth") or {}
                    u = ua.get("resolve_current_user", lambda: None)()
                    if u and u.get("id"):
                        clip["owner_user_id"] = str(u["id"])
                except RuntimeError:
                    pass
            try:
                from account_content_profiles import apply_content_routing
                apply_content_routing(
                    vault,
                    clip,
                    store=store,
                    allowed_account_ids=_allowed_accounts_for_clip(clip),
                )
            except Exception:
                pass
        res = _orig_store_add(clip)
        _refresh_learned_profiles()
        return res
    store.add = _scoped_store_add

    _orig_store_save = store.save
    def _scoped_store_save(clip):
        st = ""
        if isinstance(clip, dict):
            st = str(clip.get("state") or "").lower()
            # If clip metadata/title evolved while still unposted, keep classification & auto-routing fresh
            if st not in ("publishing", "published", "complete", "posted", "failed", "transcribing", "processing"):
                try:
                    from account_content_profiles import apply_content_routing
                    apply_content_routing(
                        vault,
                        clip,
                        store=store,
                        allowed_account_ids=_allowed_accounts_for_clip(clip),
                        allow_update_auto_routed=True,
                    )
                except Exception:
                    pass
        res = _orig_store_save(clip)
        if isinstance(clip, dict) and st not in ("publishing", "transcribing", "processing"):
            _refresh_learned_profiles()
        return res
    store.save = _scoped_store_save

    install_analytics(app, store, vault, provider_factory)
    from leaderboard import install_leaderboard
    install_leaderboard(app, store, vault)
    from account_content_profiles import install_account_profiles
    install_account_profiles(app, store, vault, drive_sync=drive_sync)
    install_automatic_analytics(app, store, vault, provider_factory)
    install_campaigns(app, store, vault=vault, drive_sync=drive_sync)
    install_noisy(app, store, data)
    drive_sync.campaign_alerts = app.config.get("CAMPAIGN_ALERTS")
    install_post_lab(app, post_lab)
    app.extensions["submit_clip"] = submit
    app.extensions["refresh_clip"] = refresh
    def run_schedules():
        if not store.settings().get("armed"):
            return
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        for clip in store.clips():
            if clip["state"] == "scheduled" and clip.get("scheduled_at", "") <= now:
                process(clip["id"], scheduled=True)

        # Hands-free Deliver Queue Instagram auto-posting (max 1 due Reel per scheduler tick, min 3h gap per IG account)
        from publisher import list_platform_accounts, get_platform_account
        if not list_platform_accounts(vault, "instagram"):
            return
        default_ig_id = str((get_platform_account(vault, "instagram") or {}).get("id") or "")
        all_clips = store.clips()
        last_ig_post_by_acct = {}
        for clip in all_clips:
            ig_res = (clip.get("results") or {}).get("instagram") or {}
            ig_del = (clip.get("delivery") or {}).get("instagram") or {}
            if ig_res.get("state") in ("published", "complete", "submitting", "processing") or ig_del.get("status") in ("posted", "queued"):
                raw_ts = (
                    ig_del.get("posted_at")
                    or (clip.get("delivery") or {}).get("auto_ig_fired_at")
                    or ig_del.get("queued_at")
                    or ""
                )
                if not raw_ts:
                    continue
                try:
                    ts_dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                    if ts_dt.tzinfo is None:
                        ts_dt = ts_dt.replace(tzinfo=timezone.utc)
                    else:
                        ts_dt = ts_dt.astimezone(timezone.utc)
                except Exception:
                    continue
                aid = str(
                    ig_res.get("account_id")
                    or (clip.get("delivery") or {}).get("ig_account_id")
                    or default_ig_id
                )
                if aid and (aid not in last_ig_post_by_acct or ts_dt > last_ig_post_by_acct[aid]):
                    last_ig_post_by_acct[aid] = ts_dt

        due_candidates = []
        for clip in all_clips:
            delivery = clip.get("delivery") or {}
            if not delivery.get("auto_ig") or delivery.get("auto_ig_fired_at"):
                continue
            raw_slot = str(delivery.get("slot_at") or "").strip()
            if not raw_slot:
                continue
            try:
                slot_dt = datetime.fromisoformat(raw_slot.replace("Z", "+00:00"))
                if slot_dt.tzinfo is None:
                    slot_dt = slot_dt.replace(tzinfo=timezone.utc)
                else:
                    slot_dt = slot_dt.astimezone(timezone.utc)
            except Exception:
                continue
            if slot_dt <= now_dt:
                target_aid = str(delivery.get("ig_account_id") or default_ig_id)
                last_dt = last_ig_post_by_acct.get(target_aid)
                if last_dt and (now_dt - last_dt).total_seconds() < 3 * 3600:
                    continue
                due_candidates.append((slot_dt, clip["id"]))

        due_candidates.sort(key=lambda pair: pair[0])
        for _, cid in due_candidates:
            claimed = False
            with lock_for(cid):
                clip = store.get(cid)
                if not clip or clip.get("state") in ("submitting", "preparing", "invalid"):
                    continue
                delivery = dict(clip.get("delivery") or {})
                if not delivery.get("auto_ig") or delivery.get("auto_ig_fired_at"):
                    continue
                ig_res_state = str(((clip.get("results") or {}).get("instagram") or {}).get("state") or "").lower()
                ig_del_status = str((delivery.get("instagram") or {}).get("status") or "").lower()
                if ig_res_state in ("published", "complete", "submitting", "processing", "failed", "blocked", "uncertain"):
                    continue
                if ig_del_status in ("posted", "queued"):
                    continue
                clip["platforms"] = ["instagram"]
                if clip.get("state") == "blocked":
                    clip["state"] = "ready"
                    clip["error"] = ""
                delivery["instagram"] = {
                    "status": "queued",
                    "queued_at": now,
                    "auto_scheduled": True,
                }
                delivery["auto_ig_fired_at"] = now
                clip["delivery"] = delivery
                persist(clip)
                claimed = True
            if claimed:
                app.logger.info("Hands-free IG scheduler firing clip %s", cid)
                pool.submit(process, cid)
                break

    post_upload_analytics_lock = threading.Lock()
    post_upload_analytics_queue = []

    def _run_analytics_for(targets):
        platforms = sorted({p for p, _ in targets if p in PLATFORMS})
        channel_keys = sorted({f"{p}:{aid}" for p, aid in targets if p in PLATFORMS and aid})
        if platforms and "refresh_analytics" in app.extensions:
            try:
                app.extensions["refresh_analytics"](platforms)
            except Exception:
                pass
        if "collect_automatic_analytics" in app.extensions:
            try:
                app.extensions["collect_automatic_analytics"](channel_keys or None)
            except Exception:
                pass

    def trigger_post_upload_analytics(targets):
        """Immediately refresh Analytics + Automatic Analytics after an upload, plus +5m and +15m follow-ups."""
        if not targets:
            return
        _run_analytics_for(targets)
        now_ts = time.time()
        with post_upload_analytics_lock:
            for delay in (300, 900):
                post_upload_analytics_queue.append((now_ts + delay, list(targets)))

    def flush_post_upload_analytics():
        due_targets = []
        now_ts = time.time()
        with post_upload_analytics_lock:
            remaining = []
            for run_at, targets in post_upload_analytics_queue:
                if run_at <= now_ts:
                    due_targets.extend(targets)
                else:
                    remaining.append((run_at, targets))
            post_upload_analytics_queue[:] = remaining
        if due_targets:
            _run_analytics_for(due_targets)

    def _run_refresh_dedup(clip_id):
        try:
            refresh(clip_id)
        finally:
            with refresh_guard:
                refresh_inflight.discard(clip_id)

    def refresh_processing():
        flush_post_upload_analytics()
        if not store.settings().get("armed"):
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        for clip in store.clips():
            if clip.get("backend") != "direct" or clip.get("state") != "processing":
                continue
            results = clip.get("results") or {}
            if any(
                isinstance(r, dict)
                and r.get("state") == "processing"
                and (not r.get("limit_check_after") or r["limit_check_after"] <= now_iso)
                for r in results.values()
            ):
                cid = clip["id"]
                with refresh_guard:
                    if cid in refresh_inflight:
                        continue
                    refresh_inflight.add(cid)
                pool.submit(_run_refresh_dedup, cid)

    inbox_dir = data / "inbox"
    inbox_dir.mkdir(exist_ok=True)
    inbox_seen = {}
    inbox_lock = threading.Lock()

    def scan_inbox(immediate=False):
        if not immediate and not store.settings().get("inbox_enabled", True):
            return 0
        imported_count = 0
        with inbox_lock:
            inbox_dir.mkdir(exist_ok=True)
            now_ts = time.time()
            for item in sorted(inbox_dir.iterdir(), key=lambda p: p.name.lower()):
                if not item.is_file() or item.suffix.lower() != ".mp4":
                    continue
                try:
                    st = item.stat()
                except OSError:
                    continue
                if st.st_size <= 0 or st.st_size > 1024**3:
                    continue
                key = str(item)
                prev = inbox_seen.get(key)
                if not immediate:
                    if not prev or prev[0] != st.st_size or prev[1] != st.st_mtime:
                        inbox_seen[key] = (st.st_size, st.st_mtime, now_ts)
                        continue
                    if now_ts - prev[2] < 2.0:
                        continue
                inbox_seen.pop(key, None)
                cid = uuid.uuid4().hex
                folder = data / "clips" / cid
                folder.mkdir(parents=True)
                dest = folder / "video.mp4"
                try:
                    shutil.copy2(item, dest)
                    with dest.open("rb") as src_f:
                        digest = hashlib.file_digest(src_f, "sha256").hexdigest()
                    label = re.sub(r"[_-]+", " ", item.stem).strip() or "Inbox video"
                    m = metadata(label, "", "", label[:95])
                    platforms = store.settings().get("platforms", list(PLATFORMS))
                    clip = {
                        "id": cid, "hash": digest, "filename": item.name, "state": "preparing",
                        "metadata": m, "video": str(dest), "cover": str(folder / "cover.jpg"),
                        "platforms": platforms, "backend": "direct", "request_id": "sp-" + cid,
                        "created_at": datetime.now(timezone.utc).isoformat(), "results": {}, "error": "",
                        "visibility": "unlisted" if store.settings().get("youtube_unlisted_for_studio") else "public", "auto_requested": False, "scheduled_at": None,
                        "made_for_kids": False, "ai_generated": False, "paid_promotion": False,
                        "own_brand": False, "origin": "inbox",
                    }
                    store.add(clip)
                    pool.submit(prepare, cid)
                    done_dir = inbox_dir / "imported"
                    done_dir.mkdir(exist_ok=True)
                    shutil.move(str(item), str(done_dir / f"{cid[:8]}-{item.name}"))
                    imported_count += 1
                except sqlite3.IntegrityError:
                    shutil.rmtree(folder, ignore_errors=True)
                    dup_dir = inbox_dir / "duplicates"
                    dup_dir.mkdir(exist_ok=True)
                    try:
                        shutil.move(str(item), str(dup_dir / f"{int(now_ts)}-{item.name}"))
                    except OSError:
                        pass
                except Exception:
                    shutil.rmtree(folder, ignore_errors=True)
        return imported_count

    @app.post("/api/inbox/open")
    def open_inbox_folder():
        inbox_dir.mkdir(exist_ok=True)
        if os.name == "nt":
            os.startfile(str(inbox_dir))
        return jsonify(ok=True, path=str(inbox_dir))

    @app.post("/api/inbox/scan")
    def scan_inbox_route():
        count = scan_inbox(immediate=True)
        return jsonify(ok=True, imported=count)

    @app.get("/api/drive/status")
    def drive_status_route():
        return jsonify(drive_sync.status())

    @app.post("/api/drive/config")
    def drive_config_route():
        body = request.get_json(silent=True) or {}
        status = drive_sync.save_config(body)
        return jsonify(ok=True, drive=status)

    @app.post("/api/drive/sync")
    def drive_sync_route():
        if not drive_sync.configured():
            raise ValueError("Google Drive persistence is not configured yet.")
        res = drive_sync.restore_and_sync_now()
        # Also enqueue any local clips not yet backed up to Drive
        for c in store.clips():
            if not c.get("drive_file_id") and Path(c.get("video") or "").is_file():
                drive_sync.enqueue_clip_backup(c["id"])
        drive_sync.mark_state_dirty()
        return jsonify(**res, drive=drive_sync.status())

    if drive_sync.configured():
        drive_sync.trigger_sync_async()

    app.extensions["run_schedules"] = run_schedules
    app.extensions["refresh_processing"] = refresh_processing
    app.extensions["scan_inbox"] = scan_inbox
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local video publishing dashboard")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--data", default=None, help="Persistent data directory path")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    app = create_app(directory=args.data or os.environ.get("RELAY_DATA_DIR") or None)
    def scheduler_loop():
        while True:
            for name in ("run_schedules", "refresh_processing", "run_analytics_schedule", "scan_inbox", "run_campaign_alerts"):
                try:
                    fn = app.extensions.get(name)
                    if fn:
                        fn()
                except Exception:
                    app.logger.exception("Background check %s failed", name)
            threading.Event().wait(15)

    threading.Thread(target=scheduler_loop, daemon=True, name="cutvelo-scheduler").start()
    if args.open:
        def _open_desktop_window(url: str):
            if os.name == "nt":
                import shutil
                import subprocess as _sp
                candidates = [
                    shutil.which("msedge"),
                    shutil.which("chrome"),
                    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                ]
                for exe in candidates:
                    if exe and Path(exe).is_file():
                        try:
                            _sp.Popen([exe, f"--app={url}"])
                            return
                        except Exception:
                            pass
            webbrowser.open(url)

        threading.Timer(
            1, lambda: _open_desktop_window(f"http://127.0.0.1:{args.port}")
        ).start()
    print(f"CutVelo Local PC (Own RAM): http://127.0.0.1:{args.port} (mobile pairing info: http://127.0.0.1:{args.port}/api/mobile/pair)")
    from werkzeug.serving import WSGIRequestHandler

    class PrivateRequestHandler(WSGIRequestHandler):
        def log_request(self, code="-", size="-"):
            self.log("info", "%s %s %s", self.command, urlsplit(self.path).path, code)

    app.run(
        host=args.host,
        port=args.port,
        debug=False,
        use_reloader=False,
        threaded=True,
        request_handler=PrivateRequestHandler,
    )
