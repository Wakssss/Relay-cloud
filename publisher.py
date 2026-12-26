"""Direct Google/Meta uploads. No TikTok client or publishing endpoint exists."""

from pathlib import Path
import re
import math
import hashlib
import threading
import time
from urllib.parse import urlsplit
import requests

PLATFORMS = ("youtube", "instagram")
TOKEN_LOCK = threading.RLock()
META_VERSION = "v27.0"
GOOGLE = "https://www.googleapis.com"
META = "https://graph.facebook.com"


class ProviderError(Exception):
    pass


class ProviderLimitError(ProviderError):
    def __init__(self,kind,delay,message):
        super().__init__(message);self.kind=kind;self.delay=delay


def decoded(response, label):
    if not 200 <= response.status_code < 300:
        try:payload=response.json()
        except ValueError:payload={}
        error=payload.get('error',{}) if isinstance(payload,dict) else {}
        debug_info=payload.get('debug_info',{}) if isinstance(payload,dict) else {}
        from publishing_limits import classify_limit
        limited=classify_limit(response,error)
        if limited:
            kind,delay=limited
            raise ProviderLimitError(kind,delay,f'{label}: provider '+kind.replace('_',' ')+'. Publishing is paused; saved uploads are preserved.')
        if isinstance(error,dict) and error.get('code')==190:
            raise ProviderError(f'{label}: Meta permission expired or was revoked. Reconnect the affected Instagram account in Connections.')
        detail=''
        if isinstance(error,dict) and error.get('message'):
            detail=str(error.get('error_user_msg') or error.get('message')).strip()[:220]
        elif isinstance(debug_info,dict) and debug_info.get('message'):
            detail=str(debug_info.get('message')).strip()[:220]
        suffix=f" ({detail})" if detail else ""
        raise ProviderError(
            f"{label} returned HTTP {response.status_code}{suffix}. Check permissions, account limits and connection settings."
        )
    try:
        data = response.json()
    except ValueError:
        raise ProviderError(f"{label} returned an unreadable response.") from None
    if not isinstance(data, dict) or data.get("error"):
        raise ProviderError(
            f"{label} rejected this operation. Check its developer settings."
        )
    return data


def summarize(clip):
    states = [
        clip.get("results", {}).get(p, {}).get("state", "ready")
        for p in clip["platforms"]
    ]
    if not states:
        return "manual_ready"
    if all(s == "published" for s in states):
        return "published"
    if any(s in ("uploading", "processing", "publishing") for s in states):
        return "processing"
    if any(s == "uncertain" for s in states):
        return "partial" if "published" in states else "uncertain"
    if any(s in ("uploaded_private", "uploaded_unlisted", "published") for s in states):
        return (
            "complete"
            if all(
                s in ("uploaded_private", "uploaded_unlisted", "published")
                for s in states
            )
            else "partial"
        )
    if all(s in ("ready", "blocked") for s in states):
        return "blocked" if "blocked" in states else "ready"
    return "partial" if "ready" in states else "failed"


def list_platform_accounts(vault, platform):
    """Return all connected accounts for *platform*, merging legacy single-account key seamlessly."""
    if platform not in PLATFORMS:
        return []
    raw_list = vault.get(platform + "_accounts")
    items = [dict(a) for a in raw_list if isinstance(a, dict) and a.get("id")] if isinstance(raw_list, list) else []
    active = vault.get(platform)
    if isinstance(active, dict) and active.get("id"):
        if not any(str(x.get("id")) == str(active["id"]) for x in items):
            items.insert(0, dict(active))
    # Deduplicate by id while preserving order
    seen = set()
    deduped = []
    for item in items:
        aid = str(item.get("id") or "").strip()
        if not aid or aid in seen:
            continue
        seen.add(aid)
        deduped.append(item)
    return deduped


def get_platform_account(vault, platform, account_id=None):
    """Resolve a specific connected account by *account_id*, or fall back to the active default."""
    if platform not in PLATFORMS:
        return {}
    if account_id:
        want = str(account_id).strip()
        for item in list_platform_accounts(vault, platform):
            if str(item.get("id")) == want:
                return item
    active = vault.get(platform)
    if isinstance(active, dict) and active.get("id"):
        return dict(active)
    items = list_platform_accounts(vault, platform)
    return items[0] if items else {}


def upsert_platform_account(vault, platform, account, set_active=True):
    """Add or update an account in {platform}_accounts while preserving all other connected accounts."""
    if platform not in PLATFORMS or not isinstance(account, dict) or not account.get("id"):
        return
    aid = str(account["id"]).strip()
    clean = dict(account)
    clean["id"] = aid
    items = list_platform_accounts(vault, platform)
    updated = False
    for idx, existing in enumerate(items):
        if str(existing.get("id")) == aid:
            # Preserve saved per-handle content differentiation & learned history settings across OAuth refreshes
            for prof_key in (
                "content_niches", "content_keywords", "content_note", "auto_route",
                "learned_niches", "learned_niche_weights", "learned_keywords",
                "learned_sample_count", "learned_history_sources", "last_learned_at",
            ):
                if prof_key not in clean and prof_key in existing:
                    clean[prof_key] = existing[prof_key]
            items[idx] = clean
            updated = True
            break
    if not updated:
        items.append(clean)
    vault.set(platform + "_accounts", items)
    current = vault.get(platform)
    if set_active or not isinstance(current, dict) or not current.get("id") or str(current.get("id")) == aid:
        vault.set(platform, clean)


def select_platform_account(vault, platform, account_id):
    """Switch the active default account for *platform* without disconnecting other saved accounts."""
    want = str(account_id or "").strip()
    items = list_platform_accounts(vault, platform)
    match = next((x for x in items if str(x.get("id")) == want), None)
    if not match:
        return None
    vault.set(platform + "_accounts", items)
    vault.set(platform, match)
    return match


def remove_platform_account(vault, platform, account_id=None):
    """Remove a single account by *account_id* (or all accounts if *account_id* is None)."""
    if platform not in PLATFORMS:
        return []
    if not account_id:
        vault.set(platform, None)
        vault.set(platform + "_accounts", [])
        return []
    want = str(account_id).strip()
    remaining = [x for x in list_platform_accounts(vault, platform) if str(x.get("id")) != want]
    vault.set(platform + "_accounts", remaining)
    current = vault.get(platform)
    if not isinstance(current, dict) or str(current.get("id") or "") == want:
        vault.set(platform, remaining[0] if remaining else None)
    return remaining


class DirectPublisher:
    def __init__(self, vault, session=None, wait=None):
        self.vault = vault
        self.session = session or requests.Session()
        self.wait = wait or threading.Event().wait

    def _public_account_summary(self, platform, a, active_id=""):
        info = {k: a.get(k, "") for k in ("id", "name", "username")}
        expired = (
            any(a.get(k, 0) and a[k] <= time.time() for k in ("refresh_token_expires_at",))
            if platform == "youtube"
            else any(a.get(k, 0) and a[k] <= time.time() for k in ("expires_at", "data_access_expires_at"))
        )
        needs = bool(a.get("auth_error")) or bool(expired)
        info["connected"] = bool(a.get("access_token")) and not needs
        info["needs_reconnect"] = needs
        info["active"] = bool(a.get("id")) and str(a.get("id")) == str(active_id)
        info["content_niches"] = list(a.get("content_niches") or [])
        info["content_keywords"] = list(a.get("content_keywords") or [])
        info["content_note"] = str(a.get("content_note") or "")
        info["auto_route"] = bool(a.get("auto_route", True))
        info["learned_niches"] = list(a.get("learned_niches") or [])
        info["learned_keywords"] = list(a.get("learned_keywords") or [])
        info["learned_sample_count"] = int(a.get("learned_sample_count") or 0)
        limit = self.active_limit(platform, a.get("id", ""))
        if limit:
            info["publishing_limit"] = limit
        if needs:
            info["connection_note"] = "Permission expired or revoked. Reconnect this account in Connections."
        return info

    def accounts(self):
        output = {}
        for platform in PLATFORMS:
            a = get_platform_account(self.vault, platform)
            output[platform] = self._public_account_summary(platform, a, active_id=a.get("id", ""))
        return output

    def accounts_list(self):
        output = {}
        for platform in PLATFORMS:
            active = get_platform_account(self.vault, platform)
            active_id = str(active.get("id") or "")
            items = list_platform_accounts(self.vault, platform)
            output[platform] = [self._public_account_summary(platform, a, active_id=active_id) for a in items]
        return output

    def token(self, platform, account_id=None):
        if platform not in PLATFORMS:raise ProviderError('Unsupported publishing platform.')
        # Shared across publisher instances: re-read encrypted storage after acquiring it.
        with TOKEN_LOCK:
            a=get_platform_account(self.vault,platform,account_id)
            active=self.vault.get(platform,{}) or {}
            is_active=bool(a.get('id')) and str(active.get('id') or '')==str(a.get('id'))
            name=a.get('name') or a.get('username') or platform.title()
            def reconnect():
                a['auth_error']='reconnect_required'
                if a.get('id'):
                    upsert_platform_account(self.vault,platform,a,set_active=is_active)
                else:
                    self.vault.set(platform,a)
                raise ProviderError(f'Reconnect {platform.title()} account {name} in Connections: permission expired or was revoked.')
            if not a.get('access_token'):raise ProviderError(f'Connect {platform.title()} in Connections first.')
            if a.get('auth_error'):reconnect()
            if platform=='instagram':
                # Facebook Page tokens do not use Google's refresh-token grant.
                # Zero/missing expiry means unknown or no fixed expiry, not already expired.
                if any(a.get(k,0) and a[k]<=time.time() for k in ('expires_at','data_access_expires_at')):reconnect()
                return a['access_token']
            if a.get('refresh_token_expires_at',0) and a['refresh_token_expires_at']<=time.time():reconnect()
            if a.get('expires_at',0)>=time.time()+90:return a['access_token']
            config=self.vault.get('youtube_config',{})
            if not a.get('refresh_token') or not config.get('client_id'):reconnect()
            response=self.session.post('https://oauth2.googleapis.com/token',data={'grant_type':'refresh_token','refresh_token':a['refresh_token'],'client_id':config['client_id'],'client_secret':config.get('client_secret','')},timeout=(15,40))
            try:payload=response.json()
            except ValueError:payload={}
            if isinstance(payload,dict) and payload.get('error')=='invalid_grant':reconnect()
            token=decoded(response,'Google token refresh')
            try:lifetime=float(token.get('expires_in',3600))
            except (ValueError,TypeError):raise ProviderError('Google returned an invalid token expiry. Try again later.') from None
            if not isinstance(token.get('access_token'),str) or not token['access_token'] or not math.isfinite(lifetime) or lifetime<=0:raise ProviderError('Google returned an invalid refresh response. Existing credentials are preserved.')
            a.update(access_token=token['access_token'],expires_at=time.time()+lifetime)
            if token.get('refresh_token'):a['refresh_token']=token['refresh_token']
            if token.get('refresh_token_expires_in'):a['refresh_token_expires_at']=time.time()+float(token['refresh_token_expires_in'])
            upsert_platform_account(self.vault,platform,a,set_active=is_active)
            return a['access_token']

    def authorization(self, platform, account_id=None):
        return {"Authorization": "Bearer " + self.token(platform, account_id=account_id)}

    def limit_key(self,platform,account,project=False):
        identity=str(account)
        if project:
            config=self.vault.get(platform+'_config',{})
            identity=config.get('client_id' if platform=='youtube' else 'app_id') or identity
        return 'publishing-limit:'+platform+':'+('project:' if project else 'account:')+hashlib.sha256(identity.encode()).hexdigest()

    def active_limit(self,platform,account):
        for project in (True,False):
            status=self.vault.get(self.limit_key(platform,account,project),{})
            if status.get('check_after',0)>time.time():return status
        return None

    def run(self, platform, clip, checkpoint, allow_new=False):
        if platform not in PLATFORMS:
            raise ProviderError(
                "TikTok is manual only; automatic publishing is disabled."
            )
        if allow_new:
            from publishing_metadata import validate_metadata
            try:validate_metadata(clip,platform)
            except ValueError as exc:raise ProviderError(str(exc)) from None
        r = clip.setdefault("results", {}).setdefault(platform, {"state": "ready"})
        target_id = (
            r.get("account_id")
            or (clip.get("target_accounts") or {}).get(platform)
            or (clip.get("delivery") or {}).get("ig_account_id" if platform == "instagram" else "yt_account_id")
            or None
        )
        a = get_platform_account(self.vault, platform, target_id)
        if not a.get("id"):
            raise ProviderError(f"Connect {platform.title()} first.")
        if target_id and str(a["id"]) != str(target_id):
            raise ProviderError(
                f"Selected {platform.title()} account is no longer connected. Choose another account or reconnect it."
            )
        if r.get("account_id") and str(r["account_id"]) != str(a["id"]):
            raise ProviderError(
                f"Reconnect the original {platform.title()} account for this video."
            )
        r.update(account_id=a["id"], account_name=a.get("username") or a.get("name", ""))
        limited=self.active_limit(platform,a['id'])
        if limited:
            raise ProviderLimitError(limited['kind'],limited['check_after']-time.time(),f"{platform.title()} account {a.get('name',a['id'])}: publishing paused by provider limits. Check again after "+time.strftime('%Y-%m-%d %H:%M UTC',time.gmtime(limited['check_after'])))
        try:
            if platform=='youtube':return self.youtube(clip,r,checkpoint,allow_new)
            return self.instagram(clip,r,checkpoint,allow_new)
        except ProviderLimitError as exc:
            status={'kind':exc.kind,'check_after':time.time()+exc.delay}
            self.vault.set(self.limit_key(platform,a['id'],project=exc.kind in ('project_quota','app_rate_limit')),status)
            # Explicit quota/rate rejection of initialisation did not create an upload.
            if r.get('stage') in ('creating_session','creating_container') and not r.get('video_id') and not r.get('container_id'):
                r.pop('stage',None)
            raise


    @staticmethod
    def session_url(uri):
        p = urlsplit(uri)
        if (
            p.scheme != "https"
            or p.hostname not in ("www.googleapis.com", "youtube.googleapis.com")
            or p.username
            or p.password
        ):
            raise ProviderError(
                "Google returned an unexpected upload host; upload stopped."
            )
        return uri

    @staticmethod
    def youtube_category_id(clip):
        from content import detect_category_info
        return detect_category_info(clip=clip)["id"]

    @staticmethod
    def youtube_tags_for_clip(clip):
        from content import STOP as _FILLER_TAGS, detect_category_info
        m = clip.get("metadata") or {}
        cat = detect_category_info(clip=clip)
        raw = list(m.get("youtube_hashtags", m.get("hashtags", [])))
        out = []
        seen = set()
        for t in raw + list(cat["tags"]):
            bare = str(t or "").lstrip("#").strip().lower()
            if not bare or bare in _FILLER_TAGS or bare in seen:
                continue
            # Keep within YouTube's 500-character total tag budget.
            projected = sum(len(x) + (2 if " " in x else 0) for x in out + [bare]) + len(out)
            if projected > 500:
                continue
            seen.add(bare)
            out.append(bare)
        return out or [str(t).lstrip("#").strip().lower() for t in raw if str(t).strip()]

    def youtube(self, clip, r, checkpoint, allow_new):
        private_name = "upload:" + clip["id"] + ":youtube"
        private = self.vault.get(private_name, {})
        video = Path(clip["video"])
        size = video.stat().st_size
        headers = self.authorization("youtube", account_id=r.get("account_id"))
        if not r.get("video_id"):
            uri = private.get("session_url")
            if not uri:
                if not allow_new or r.get("stage"):
                    raise ProviderError(
                        "No recoverable YouTube session. Check Studio before creating another upload."
                    )
                m = clip["metadata"]
                r.update(state="uploading", stage="creating_session")
                checkpoint()
                from content import lowercase_hashtags
                clean_tags = self.youtube_tags_for_clip(clip)
                body = {
                    "snippet": {
                        "title": lowercase_hashtags(m["youtube_title"]),
                        "description": lowercase_hashtags(m["youtube_description"]),
                        "tags": clean_tags,
                        "categoryId": self.youtube_category_id(clip),
                    },
                    "status": {
                        "privacyStatus": clip.get("visibility", "public"),
                        "selfDeclaredMadeForKids": clip.get("made_for_kids", False),
                        "containsSyntheticMedia": clip.get("ai_generated", False),
                    },
                    "paidProductPlacementDetails": {
                        "hasPaidProductPlacement": clip.get("paid_promotion", False)
                    },
                }
                response = self.session.post(
                    GOOGLE + "/upload/youtube/v3/videos",
                    params={
                        "uploadType": "resumable",
                        "part": "snippet,status,paidProductPlacementDetails",
                    },
                    headers=headers
                    | {
                        "X-Upload-Content-Length": str(size),
                        "X-Upload-Content-Type": "video/mp4",
                    },
                    json=body,
                    timeout=(20, 60),
                    allow_redirects=False,
                )
                if response.status_code not in (200, 201):
                    decoded(response, "YouTube upload initialization")
                uri = self.session_url(response.headers.get("Location", ""))
                self.vault.set(private_name, {"session_url": uri})
                r["stage"] = "session_saved"
                checkpoint()
            else:
                self.session_url(uri)
            response = self.session.put(
                uri,
                headers=headers
                | {"Content-Length": "0", "Content-Range": f"bytes */{size}"},
                data=b"",
                timeout=(20, 60),
                allow_redirects=False,
            )
            if response.status_code in (200, 201):
                r["video_id"] = decoded(response, "YouTube upload status")["id"]
            elif response.status_code == 308:
                if not getattr(self, "permit", lambda: True)():
                    r.update(
                        state="blocked",
                        error="Live posting is off. This upload session is preserved.",
                    )
                    checkpoint()
                    return
                match = re.fullmatch(
                    r"bytes=0-(\d+)", response.headers.get("Range", "")
                )
                offset = int(match[1]) + 1 if match else 0
                if offset >= size:
                    raise ProviderError(
                        "YouTube has all bytes but no video ID yet. Check this session again."
                    )
                with video.open("rb") as source:
                    source.seek(offset)
                    response = self.session.put(
                        uri,
                        headers=headers
                        | {
                            "Content-Type": "video/mp4",
                            "Content-Length": str(size - offset),
                            "Content-Range": f"bytes {offset}-{size - 1}/{size}",
                        },
                        data=source,
                        timeout=(20, 600),
                        allow_redirects=False,
                    )
                if response.status_code == 308:
                    r.update(state="uploading", stage="session_saved")
                    checkpoint()
                    return
                r["video_id"] = decoded(response, "YouTube video upload")["id"]
            else:
                decoded(response, "YouTube resumable session")
            r.update(
                state="processing",
                stage="uploaded",
                url="https://www.youtube.com/watch?v=" + r["video_id"],
            )
            checkpoint()
        response = self.session.get(
            GOOGLE + "/youtube/v3/videos",
            params={"id": r["video_id"], "part": "status,processingDetails"},
            headers=headers,
            timeout=(15, 45),
        )
        items = decoded(response, "YouTube video status").get("items", [])
        if not items:
            r["state"] = "processing"
            checkpoint()
            return
        status = items[0]["status"]
        r["actual_visibility"] = status.get("privacyStatus")
        if status.get("uploadStatus") in ("failed", "rejected", "deleted"):
            r.update(
                state="failed",
                error="YouTube rejected or removed the uploaded video. Check Studio.",
            )
        elif status.get("uploadStatus") == "processed":
            # Only upload custom thumbnail after YouTube finishes Shorts/video processing cleanly.
            if not r.get("thumbnail_attempted"):
                r["thumbnail_attempted"] = True
                checkpoint()
                try:
                    with Path(clip["cover"]).open("rb") as cover:
                        t_resp = self.session.post(
                            GOOGLE + "/upload/youtube/v3/thumbnails/set",
                            params={"videoId": r["video_id"]},
                            headers=headers | {"Content-Type": "image/jpeg"},
                            data=cover,
                            timeout=(20, 90),
                        )
                    decoded(t_resp, "YouTube thumbnail")
                except ProviderLimitError:
                    raise
                except Exception:
                    r.setdefault("warnings", []).append(
                        "YouTube did not confirm the custom thumbnail. Use the downloaded cover in Studio; Shorts surfaces may choose a video frame."
                    )
            visibility = status.get("privacyStatus", "private")
            r["state"] = (
                "published" if visibility == "public" else "uploaded_" + visibility
            )
            if visibility != clip.get("visibility", "public"):
                r.setdefault("warnings", []).append(
                    "YouTube visibility differs from your request. Check Studio; Relay will not silently change it."
                )
        else:
            r["state"] = "processing"
        checkpoint()

    def instagram_quota(self, account_id=None):
        account=get_platform_account(self.vault,'instagram',account_id);config=self.vault.get('instagram_config',{})
        data=decoded(self.session.get(META+'/'+config.get('version',META_VERSION)+'/'+account['id']+'/content_publishing_limit',params={'fields':'quota_usage,config'},headers=self.authorization('instagram',account_id=account['id']),timeout=(15,40)),'Instagram publishing limit')
        rows=data.get('data',[])
        if not rows or not isinstance(rows[0],dict):raise ProviderError('Instagram did not return publishing quota information; remaining quota is unknown.')
        row=rows[0];configuration=row.get('config',{})
        try:usage=int(row['quota_usage']);total=int(configuration['quota_total']);duration=int(configuration.get('quota_duration',86400))
        except (KeyError,ValueError,TypeError):raise ProviderError('Instagram quota response could not be read; remaining quota is unknown.') from None
        if usage<0 or total<1 or duration<1:raise ProviderError('Instagram returned invalid quota values.')
        status={'account_id':account['id'],'name':account.get('name','Instagram'),'quota_usage':usage,'quota_total':total,'quota_duration':duration,'checked_at':time.time()}
        self.vault.set('instagram_publishing_quota',status)
        return status

    def instagram_trending_audio(self, audio_type="music", query="", account_id=None):
        """Fetch live trending or searched Instagram Reels audio tracks via Meta's official /ig_audio API."""
        if audio_type not in ("music", "original_sound"):
            audio_type = "music"
        config = self.vault.get("instagram_config", {})
        version = config.get("version", META_VERSION)
        if not re.fullmatch(r"v\d+\.\d+", version):
            raise ProviderError("Invalid Meta API version.")
        account = get_platform_account(self.vault, "instagram", account_id)
        if not account.get("id") or not account.get("access_token"):
            raise ProviderError("Connect Instagram in Connections first.")
        base = META + "/" + version
        headers = self.authorization("instagram", account_id=account["id"])
        params = {"audio_type": audio_type, "user_id": account["id"]}
        q = str(query or "").strip()
        if q:
            params["search_query"] = q[:100]
        data = decoded(
            self.session.get(base + "/ig_audio", params=params, headers=headers, timeout=(10, 30)),
            "Instagram trending audio",
        )
        raw_items = data.get("audio") or data.get("data") or []
        tracks = []
        for item in raw_items:
            aid = str(item.get("audio_id") or item.get("id") or "").strip()
            if not aid:
                continue
            tracks.append({
                "audio_id": aid,
                "title": str(item.get("title") or "Untitled sound"),
                "display_artist": str(item.get("display_artist") or item.get("ig_username") or ""),
                "audio_type": str(item.get("audio_type") or audio_type),
                "duration_in_ms": item.get("duration_in_ms"),
                "preview_url": str(item.get("on_platform_audio_preview_link") or ""),
            })
        return tracks

    def _resolve_instagram_audio_config(self, clip, account_id=None):
        """Return Meta audio_configuration dict (video_volume=100, audio_volume=20) unless overruled by campaign rules."""
        ig_audio = clip.get("instagram_audio")
        if not isinstance(ig_audio, dict) or not ig_audio.get("enabled"):
            return None, None
        # Campaign rules ALWAYS overrule added/trending music.
        plan = (clip.get("studio_provenance") or {}).get("campaign")
        from music_beats import music_block_reason
        if music_block_reason(plan):
            return None, "overruled_by_campaign"
        try:
            audio_vol = max(1, min(100, int(round(float(ig_audio.get("audio_volume", 20))))))
            video_vol = max(1, min(100, int(round(float(ig_audio.get("video_volume", 100))))))
        except (TypeError, ValueError):
            audio_vol, video_vol = 20, 100
        audio_id = str(ig_audio.get("audio_id") or "").strip()
        chosen_meta = {
            "audio_id": audio_id,
            "title": ig_audio.get("title", ""),
            "display_artist": ig_audio.get("display_artist", ""),
            "audio_volume": audio_vol,
            "video_volume": video_vol,
        }
        if not audio_id and ig_audio.get("mode") == "auto_trending":
            audio_type = ig_audio.get("audio_type", "music")
            blob = " ".join([
                str((clip.get("metadata") or {}).get("youtube_title", "")),
                str((clip.get("metadata") or {}).get("instagram_title", "")),
                str((plan or {}).get("title", "")),
                str(clip.get("filename", "")),
            ]).lower()
            theme_query = ""
            if any(w in blob for w in ("christmas", "holiday", "santa", "xmas", "gift", "walmart", "target")):
                theme_query = "christmas"
            pool = []
            seen_ids = set()
            if theme_query:
                try:
                    for tr in self.instagram_trending_audio(audio_type=audio_type, query=theme_query, account_id=account_id)[:12]:
                        dur = tr.get("duration_in_ms")
                        if dur is not None and dur < 15000:
                            continue
                        if tr["audio_id"] not in seen_ids:
                            seen_ids.add(tr["audio_id"])
                            pool.append(tr)
                except Exception:
                    pass
            tracks = self.instagram_trending_audio(
                audio_type=audio_type,
                account_id=account_id,
            )
            for tr in tracks[:15]:
                dur = tr.get("duration_in_ms")
                if dur is not None and dur < 15000:
                    continue
                if tr["audio_id"] not in seen_ids:
                    seen_ids.add(tr["audio_id"])
                    pool.append(tr)
            if not pool:
                return None, "no_trending_audio_returned"
            pool = pool[:16]
            # Combine vault history + recent published clip receipts so consecutive Reels rotate cleanly
            vault_recent = [str(x) for x in (self.vault.get("instagram_recent_audio_ids") or []) if x]
            clip_recent = [str(x) for x in (getattr(self, "recent_instagram_audio_ids", None) or []) if x]
            recent = list(clip_recent)
            for aid in vault_recent:
                if aid in recent:
                    recent.remove(aid)
                recent.append(aid)
            window = min(12, max(1, len(pool) - 1))
            recent_set = set(recent[-window:]) if recent else set()
            candidates = [tr for tr in pool if tr["audio_id"] not in recent_set]
            if not candidates:
                last_used = recent[-1] if recent else ""
                candidates = [tr for tr in pool if tr["audio_id"] != last_used] or pool
            # Prefer a fresh trending sound matching clip keywords; otherwise take highest-ranked fresh track
            keywords = [w for w in re.findall(r"[a-z0-9]{3,}", blob) if w not in ("the", "and", "for", "with", "this", "that", "from", "clip", "video", "short", "shorts", "grab", "yours", "now")]
            best = candidates[0]
            best_hits = 0
            for tr in candidates:
                t_blob = (tr["title"] + " " + tr["display_artist"]).lower()
                hits = sum(1 for kw in keywords if kw in t_blob)
                if hits > best_hits:
                    best_hits = hits
                    best = tr
            audio_id = best["audio_id"]
            chosen_meta.update(audio_id=audio_id, title=best["title"], display_artist=best["display_artist"])
            next_recent = [x for x in recent if x != audio_id] + [audio_id]
            self.vault.set("instagram_recent_audio_ids", next_recent[-20:])
        if not audio_id:
            return None, None
        return {"audio_id": audio_id, "audio_volume": audio_vol, "video_volume": video_vol}, chosen_meta

    def instagram(self, clip, r, checkpoint, allow_new):
        config = self.vault.get("instagram_config", {})
        version = config.get("version", META_VERSION)
        if not re.fullmatch(r"v\d+\.\d+", version):
            raise ProviderError("Invalid Meta API version.")
        account = get_platform_account(self.vault, "instagram", r.get("account_id"))
        base = META + "/" + version
        headers = self.authorization("instagram", account_id=account.get("id"))
        if r.get("media_id"):
            self.instagram_link(base, r, headers, checkpoint)
            return
        if not r.get("container_id"):
            if clip.get('ai_generated') or clip.get('paid_promotion'):
                warning='Disclosure settings were requested. Verify the AI/paid-partnership labels in Instagram; API acceptance alone does not confirm that the labels are displayed.'
                if warning not in r.setdefault('warnings',[]):r['warnings'].append(warning)
            saved_quota=self.vault.get('instagram_publishing_quota',{})
            if saved_quota.get('account_id')==account['id']:
                quota=self.instagram_quota(account_id=account['id'])
                if quota['quota_usage']>=quota['quota_total']:
                    raise ProviderLimitError('channel_publish_limit',900,'Instagram account '+account.get('name',account['id'])+': current publishing quota is full. Check again later; no new container was created.')
            if not allow_new or r.get("stage"):
                raise ProviderError(
                    "No confirmed Instagram container. Check your profile before creating another post."
                )
            r.update(state="uploading", stage="creating_container")
            checkpoint()
            from content import sanitize_instagram_caption, INSTAGRAM_MAX_HASHTAGS
            body = {
                "media_type": "REELS",
                "upload_type": "resumable",
                "caption": sanitize_instagram_caption(clip["metadata"]["instagram_title"], INSTAGRAM_MAX_HASHTAGS),
                "share_to_feed": True,
                "thumb_offset": int((clip.get("cover_time") or 1) * 1000),
                "is_ai_generated": clip.get("ai_generated", False),
                "is_paid_partnership": clip.get("paid_promotion", False),
            }
            try:
                audio_cfg, audio_info = self._resolve_instagram_audio_config(clip, account_id=account.get("id"))
                if audio_cfg:
                    body["audio_configuration"] = audio_cfg
                    r["instagram_audio"] = audio_info
                elif audio_info == "overruled_by_campaign":
                    r.setdefault("warnings", []).append("Instagram trending audio skipped because campaign rules prohibit added music.")
            except Exception:
                r.setdefault("warnings", []).append("Instagram trending audio lookup failed; publishing with original clip audio.")
            if clip.get("instagram_cover_url"):
                body["cover_url"] = clip["instagram_cover_url"]
            response = self.session.post(
                base + "/" + account["id"] + "/media",
                headers=headers,
                json=body,
                timeout=(20, 60),
            )
            created = decoded(response, "Instagram container")
            r["container_id"] = created["id"]
            if isinstance(created.get("uri"), str) and created["uri"].startswith("https://rupload.facebook.com/"):
                r["upload_uri"] = created["uri"]
            r["stage"] = "container_saved"
            checkpoint()
        if r.get("stage") in ("container_saved", "uploading_bytes"):
            video = Path(clip["video"])
            r["stage"] = "uploading_bytes"
            checkpoint()
            upload_url = (
                r.get("upload_uri")
                if isinstance(r.get("upload_uri"), str) and r["upload_uri"].startswith("https://rupload.facebook.com/")
                else ("https://rupload.facebook.com/ig-api-upload/" + version + "/" + r["container_id"])
            )
            file_size = str(video.stat().st_size)
            response = None
            for up_try in range(2):
                with video.open("rb") as source:
                    response = self.session.post(
                        upload_url,
                        headers={
                            "Authorization": "OAuth " + self.token("instagram", account_id=account.get("id")),
                            "offset": "0",
                            "file_size": file_size,
                            "Content-Type": "application/octet-stream",
                        },
                        data=source,
                        timeout=(20, 600),
                    )
                if 200 <= response.status_code < 300:
                    break
                if up_try == 0 and response.status_code in (400, 408, 429, 500, 502, 503, 504):
                    time.sleep(2.5)
                    continue
                break
            if decoded(response, "Instagram video upload").get("success") is not True:
                raise ProviderError(
                    "Instagram did not confirm the bytes. Check this container."
                )
            r.update(stage="uploaded", state="processing")
            checkpoint()
        for attempt in range(6):
            response = self.session.get(
                base + "/" + r["container_id"],
                params={"fields": "status_code"},
                headers=headers,
                timeout=(15, 45),
            )
            status = decoded(response, "Instagram processing status").get("status_code")
            r["container_status"] = status
            checkpoint()
            if status in ("ERROR", "EXPIRED"):
                r.update(
                    state="failed",
                    error="Instagram could not process this container. Check its media requirements.",
                )
                checkpoint()
                return
            if status == "PUBLISHED":
                r.update(state="published", stage="published", error="")
                r.setdefault("warnings", []).append(
                    "Meta confirms the container is published. Its post link was not recovered; check your Instagram profile."
                )
                checkpoint()
                return
            if status == "FINISHED":
                if r.get("stage") == "publishing":
                    raise ProviderError(
                        "Instagram publish response was lost. Check the profile; Relay will not publish this container twice."
                    )
                if not getattr(self, "permit", lambda: True)():
                    r.update(
                        state="processing",
                        error="Live posting is off. Container is ready but has not been published.",
                    )
                    checkpoint()
                    return
                # Recheck current campaign rules even for a previously saved container.
                getattr(self,'campaign_permit',lambda platform,clip:None)('instagram',clip)
                r.update(stage="publishing", state="publishing")
                checkpoint()
                response = self.session.post(
                    base + "/" + account["id"] + "/media_publish",
                    json={"creation_id": r["container_id"]},
                    headers=headers,
                    timeout=(20, 90),
                )
                r["media_id"] = decoded(response, "Instagram publish")["id"]
                r.update(state="published", stage="published")
                checkpoint()
                self.instagram_link(base, r, headers, checkpoint)
                return
            if attempt < 5:
                r["state"] = "processing"
                checkpoint()
                self.wait(60)
        r.update(
            state="processing",
            error="Instagram is still processing. Continue/check status on this same container.",
        )
        checkpoint()

    def instagram_link(self, base, r, headers, checkpoint):
        response = self.session.get(
            base + "/" + r["media_id"],
            params={"fields": "permalink"},
            headers=headers,
            timeout=(15, 45),
        )
        url = decoded(response, "Instagram post link").get("permalink", "")
        if url.startswith("https://"):
            r["url"] = url
        r["state"] = "published"
        r["error"] = ""
        checkpoint()
