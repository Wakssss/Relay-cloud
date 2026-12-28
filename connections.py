"""Browser-bound OAuth for accounts owned/authorized by the app user."""

import base64
import hashlib
from html import escape
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import urlencode

from flask import Blueprint, request, jsonify, redirect
import requests

from publisher import (
    decoded,
    ProviderError,
    META,
    META_VERSION,
    GOOGLE,
    PLATFORMS,
    list_platform_accounts,
    upsert_platform_account,
    select_platform_account,
    remove_platform_account,
)

GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
)
META_SCOPES = (
    "pages_show_list",
    "pages_read_engagement",
    "instagram_basic",
    "instagram_content_publish",
    "instagram_manage_insights",
)


def bootstrap_oauth_from_env(vault):
    """Hydrate Google (YouTube) and Meta (Instagram) OAuth app credentials from Render env vars."""
    # 1. Google / YouTube OAuth
    yt_cur = vault.get("youtube_config") or {}
    if not (yt_cur.get("client_id") and yt_cur.get("client_secret")):
        raw_json = os.environ.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
        cid = (
            os.environ.get("GOOGLE_CLIENT_ID")
            or os.environ.get("YOUTUBE_CLIENT_ID")
            or ""
        ).strip()
        csec = (
            os.environ.get("GOOGLE_CLIENT_SECRET")
            or os.environ.get("YOUTUBE_CLIENT_SECRET")
            or ""
        ).strip()
        if raw_json and not (cid and csec):
            try:
                parsed = json.loads(raw_json)
                g = parsed.get("installed") or parsed.get("web") or parsed
                cid = str(g.get("client_id") or "").strip()
                csec = str(g.get("client_secret") or "").strip()
            except Exception:
                pass
        if cid and csec:
            vault.set("youtube_config", {"client_id": cid, "client_secret": csec})

    # 2. Meta / Instagram OAuth
    ig_cur = vault.get("instagram_config") or {}
    if not (ig_cur.get("app_id") and ig_cur.get("app_secret")):
        app_id = (
            os.environ.get("META_APP_ID")
            or os.environ.get("INSTAGRAM_APP_ID")
            or ""
        ).strip()
        app_secret = (
            os.environ.get("META_APP_SECRET")
            or os.environ.get("INSTAGRAM_APP_SECRET")
            or ""
        ).strip()
        if app_id and app_secret:
            cfg = {"app_id": app_id, "app_secret": app_secret}
            cfg_id = (
                os.environ.get("META_CONFIG_ID")
                or os.environ.get("INSTAGRAM_CONFIG_ID")
                or ""
            ).strip()
            ver = (
                os.environ.get("META_VERSION")
                or os.environ.get("INSTAGRAM_VERSION")
                or ""
            ).strip()
            if cfg_id:
                cfg["config_id"] = cfg_id
            if ver:
                cfg["version"] = ver
            vault.set("instagram_config", cfg)


def install_connections(app, vault, store, publisher_factory, session=None):
    http = session or requests.Session()
    routes = Blueprint("connections", __name__)
    pending = {}
    lock = threading.Lock()

    def disarm():
        settings = store.settings()
        settings.update(armed=False, auto=False)
        store.save_settings(settings)
        ds = app.config.get("DRIVE_SYNC")
        if ds:
            ds.mark_state_dirty()

    @routes.post("/api/connections/config")
    def config():
        body = request.get_json(silent=True) or {}
        text = str(body.get("google_client_json", "")).strip()
        if text:
            try:
                parsed = json.loads(text)
                google = parsed.get("installed") or parsed.get("web")
                if (
                    not google
                    or not google.get("client_id")
                    or not google.get("client_secret")
                ):
                    raise ValueError()
            except (ValueError, AttributeError, TypeError):
                raise ValueError(
                    "Choose the OAuth client JSON downloaded from your Google Cloud project."
                ) from None
            safe = {k: google[k] for k in ("client_id", "client_secret")}
            if safe != vault.get("youtube_config"):
                vault.set("youtube_config", safe)
                remove_platform_account(vault, "youtube", None)
                disarm()
        current = vault.get("instagram_config", {})
        meta_requested = bool(
            current
            or str(body.get("meta_app_id", "")).strip()
            or str(body.get("meta_app_secret", "")).strip()
        )
        for key, field in [
            ("app_id", "meta_app_id"),
            ("app_secret", "meta_app_secret"),
            ("config_id", "meta_config_id"),
            ("version", "meta_version"),
        ]:
            value = str(body.get(field, "")).strip()
            if value and meta_requested:
                current[key] = value
        if current:
            if not str(current.get("app_id", "")).isdigit():
                raise ValueError("Meta App ID must be numeric.")
            if not re.fullmatch(r"v\d+\.\d+", current.get("version", META_VERSION)):
                raise ValueError("Use a Meta API version such as v27.0.")
            if current != vault.get("instagram_config"):
                vault.set("instagram_config", current)
                remove_platform_account(vault, "instagram", None)
                vault.set("meta_pages", None)
                disarm()
        return jsonify(ok=True)

    @routes.post("/api/connections/<platform>/start")
    def start(platform):
        if platform not in PLATFORMS:
            raise ValueError("TikTok is manual only.")
        bootstrap_oauth_from_env(vault)
        config = vault.get(platform + "_config", {})
        if platform == "youtube" and not config.get("client_id"):
            raise ValueError(
                "YouTube 1-tap connect isn't configured on the server yet. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in Render Environment."
            )
        if platform == "instagram" and not (
            config.get("app_id") and config.get("app_secret")
        ):
            raise ValueError(
                "Instagram 1-tap connect isn't configured on the server yet. Add META_APP_ID and META_APP_SECRET in Render Environment."
            )
        body = request.get_json(silent=True) or {}
        raw_ret = str(body.get("return_url") or "").strip()
        is_mobile_scheme = bool(re.match(r"^(?:exp|exps|relay|cutvelo)://", raw_ret, re.I))
        is_mobile = bool(
            request.headers.get("X-Relay-Mobile-Token")
            or request.headers.get("X-User-Token")
            or request.headers.get("Authorization")
            or is_mobile_scheme
        )
        if is_mobile_scheme:
            return_url = raw_ret
        elif re.match(r"^/(?:app|deliver|studio|campaigns|analytics)(?:\?[^\s#]*)?$", raw_ret):
            return_url = raw_ret
        else:
            return_url = ""
        state = secrets.token_urlsafe(32)
        binding = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        callback = request.host_url.rstrip("/") + "/auth/" + platform + "/callback"
        ua = app.extensions.get("user_auth") or {}
        current_user = ua.get("resolve_current_user", lambda: None)()
        with lock:
            for k in list(pending):
                if pending[k]["expires"] < time.time():
                    pending.pop(k)
            pending[state] = {
                "platform": platform,
                "binding": binding,
                "expires": time.time() + 600,
                "verifier": verifier,
                "callback": callback,
                "mobile": is_mobile,
                "return_url": return_url,
                "user_id": str((current_user or {}).get("id") or ""),
                "user_handle": str((current_user or {}).get("handle") or ""),
            }
        if platform == "youtube":
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .rstrip(b"=")
                .decode()
            )
            url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(
                {
                    "client_id": config["client_id"],
                    "redirect_uri": callback,
                    "response_type": "code",
                    "scope": " ".join(GOOGLE_SCOPES),
                    "state": state,
                    "access_type": "offline",
                    "prompt": "select_account consent",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                }
            )
        else:
            params = {
                "client_id": config["app_id"],
                "redirect_uri": callback,
                "response_type": "code",
                "scope": ",".join(META_SCOPES),
                "state": state,
            }
            if config.get("config_id"):
                params["config_id"] = config["config_id"]
            url = (
                "https://www.facebook.com/"
                + config.get("version", META_VERSION)
                + "/dialog/oauth?"
                + urlencode(params)
            )
        response = jsonify(url=url, callback=callback)
        response.set_cookie(
            "relay_oauth_" + state[:12],
            binding,
            httponly=True,
            samesite="Lax",
            secure=request.is_secure,
            max_age=600,
            path="/auth/",
        )
        return response

    @routes.get("/auth/<platform>/callback")
    def callback(platform):
        state = request.args.get("state", "")
        with lock:
            item = pending.pop(state, None)
        binding = request.cookies.get("relay_oauth_" + state[:12], "")
        cookie_ok = item and (
            item.get("mobile") or secrets.compare_digest(binding, item["binding"])
        )
        if (
            not item
            or item["platform"] != platform
            or item["expires"] < time.time()
            or not cookie_ok
        ):
            return (
                "Connection expired or browser did not match. Return to Relay and Connect again.",
                400,
            )
        if request.args.get("error") or not request.args.get("code"):
            err_msg = str(request.args.get("error_description") or request.args.get("error") or "Account permission was not granted. Try again.")
            if item.get("mobile") and item.get("return_url"):
                sep = "&" if "?" in item["return_url"] else "?"
                return redirect(item["return_url"] + sep + urlencode({"oauth_error": err_msg}))
            return (
                "Account permission was not granted. Return to CutVelo to try again.",
                400,
            )
        config = vault.get(platform + "_config", {})
        try:
            if platform == "youtube":
                tokens = decoded(
                    http.post(
                        "https://oauth2.googleapis.com/token",
                        data={
                            "grant_type": "authorization_code",
                            "code": request.args["code"],
                            "client_id": config["client_id"],
                            "client_secret": config["client_secret"],
                            "redirect_uri": item["callback"],
                            "code_verifier": item["verifier"],
                        },
                        timeout=(15, 45),
                    ),
                    "Google sign-in",
                )
                granted = set(tokens.get("scope", "").split())
                if not set(GOOGLE_SCOPES) <= granted:
                    raise ProviderError(
                        "Grant both YouTube upload and channel-read permissions, then reconnect."
                    )
                if not tokens.get("refresh_token"):
                    raise ProviderError(
                        "Google did not grant offline access. Reconnect and grant the requested access."
                    )
                channels = decoded(
                    http.get(
                        GOOGLE + "/youtube/v3/channels",
                        params={"part": "snippet", "mine": "true"},
                        headers={"Authorization": "Bearer " + tokens["access_token"]},
                        timeout=(15, 45),
                    ),
                    "YouTube channel lookup",
                ).get("items", [])
                if len(channels) != 1:
                    raise ProviderError(
                        "Choose one YouTube channel during sign-in and connect again."
                    )
                channel = channels[0]
                owner_uid = str(item.get("user_id") or "").strip()
                owner_handle = str(item.get("user_handle") or "").strip()
                if owner_uid:
                    ua = app.extensions.get("user_auth") or {}
                    claim_fn = ua.get("claim_social_account")
                    if claim_fn:
                        try:
                            claim_fn(
                                "youtube",
                                channel["id"],
                                {"id": owner_uid, "handle": owner_handle},
                                channel["snippet"]["title"],
                            )
                        except ValueError as err:
                            raise ProviderError(str(err)) from None
                upsert_platform_account(
                    vault,
                    "youtube",
                    {
                        "id": channel["id"],
                        "name": channel["snippet"]["title"],
                        "owner_user_id": owner_uid,
                        "access_token": tokens["access_token"],
                        "refresh_token": tokens["refresh_token"],
                        "scopes": sorted(granted),
                        "refresh_token_expires_at": time.time()+float(tokens["refresh_token_expires_in"]) if tokens.get("refresh_token_expires_in") else 0,
                        "expires_at": time.time() + tokens.get("expires_in", 3600),
                    },
                    set_active=(not owner_uid or not vault.get("youtube")),
                )
            else:
                base = META + "/" + config.get("version", META_VERSION)
                tokens = decoded(
                    http.get(
                        base + "/oauth/access_token",
                        params={
                            "client_id": config["app_id"],
                            "client_secret": config["app_secret"],
                            "redirect_uri": item["callback"],
                            "code": request.args["code"],
                        },
                        timeout=(15, 45),
                    ),
                    "Meta sign-in",
                )
                long = decoded(
                    http.get(
                        base + "/oauth/access_token",
                        params={
                            "grant_type": "fb_exchange_token",
                            "client_id": config["app_id"],
                            "client_secret": config["app_secret"],
                            "fb_exchange_token": tokens["access_token"],
                        },
                        timeout=(15, 45),
                    ),
                    "Meta token exchange",
                )
                pages = []
                after = None
                for _ in range(20):
                    params = {
                        "fields": "id,name,access_token,instagram_business_account{id,username}",
                        "limit": 100,
                    }
                    if after:
                        params["after"] = after
                    result = decoded(
                        http.get(
                            base + "/me/accounts",
                            params=params,
                            headers={"Authorization": "Bearer " + long["access_token"]},
                            timeout=(15, 45),
                        ),
                        "Facebook Pages lookup",
                    )
                    for p in result.get("data", []):
                        ig = p.get("instagram_business_account")
                        if ig and p.get("access_token"):
                            pages.append(
                                {
                                    "id": ig["id"],
                                    "name": ig.get("username") or p["name"],
                                    "username": ig.get("username", ""),
                                    "page_id": p["id"],
                                    "access_token": p["access_token"],
                                }
                            )
                    if not result.get("paging", {}).get("next"):
                        break
                    after = result.get("paging", {}).get("cursors", {}).get("after")
                    if not after:
                        break
                if not pages:
                    # Business portfolio Pages can be omitted by /me/accounts.
                    # Only look up Page IDs explicitly authorized in this token.
                    authorization = decoded(
                        http.get(
                            base + "/debug_token",
                            params={"input_token": long["access_token"]},
                            headers={"Authorization": "Bearer " + config["app_id"] + "|" + config["app_secret"]},
                            timeout=(15, 45),
                        ),
                        "Meta authorization lookup",
                    ).get("data", {})
                    targets = set()
                    if authorization.get("is_valid") and str(authorization.get("app_id")) == config["app_id"]:
                        for grant in authorization.get("granular_scopes", []):
                            if grant.get("scope") == "pages_show_list":
                                targets.update(str(id) for id in grant.get("target_ids", []) if str(id).isdigit())
                    for page_id in sorted(targets)[:100]:
                        page = decoded(
                            http.get(
                                base + "/" + page_id,
                                params={"fields": "id,name,access_token,instagram_business_account{id,username}"},
                                headers={"Authorization": "Bearer " + long["access_token"]},
                                timeout=(15, 45),
                            ),
                            "Authorized Facebook Page lookup",
                        )
                        ig = page.get("instagram_business_account")
                        if ig and page.get("access_token"):
                            pages.append({"id": ig["id"], "name": ig.get("username") or page["name"], "username": ig.get("username", ""), "page_id": page["id"], "access_token": page["access_token"]})
                if not pages:
                    raise ProviderError(
                        "No eligible Instagram account found. Link a professional Instagram account to a Facebook Page you manage, then reconnect."
                    )
                owner_uid = str(item.get("user_id") or "").strip()
                owner_handle = str(item.get("user_handle") or "").strip()
                if owner_uid:
                    ua = app.extensions.get("user_auth") or {}
                    claim_fn = ua.get("claim_social_account")
                    allowed_pages = []
                    conflict_err = None
                    for page_acc in pages:
                        if claim_fn:
                            try:
                                claim_fn(
                                    "instagram",
                                    page_acc["id"],
                                    {"id": owner_uid, "handle": owner_handle},
                                    page_acc.get("username") or page_acc.get("name") or "",
                                )
                                page_acc["owner_user_id"] = owner_uid
                                allowed_pages.append(page_acc)
                            except ValueError as err:
                                conflict_err = str(err)
                        else:
                            page_acc["owner_user_id"] = owner_uid
                            allowed_pages.append(page_acc)
                    if not allowed_pages:
                        raise ProviderError(
                            conflict_err
                            or "This Instagram account is already connected to another CutVelo account. Disconnect it there first."
                        )
                    pages = allowed_pages
                existing_pages = [p for p in (vault.get("meta_pages") or []) if isinstance(p, dict) and p.get("id")]
                merged_pages = {str(p["id"]): p for p in existing_pages}
                for page_acc in pages:
                    merged_pages[str(page_acc["id"])] = page_acc
                vault.set("meta_pages", list(merged_pages.values()))
                for idx, page_acc in enumerate(pages):
                    upsert_platform_account(vault, "instagram", page_acc, set_active=(idx == 0 and not vault.get("instagram")))
            ds = app.config.get("DRIVE_SYNC")
            if ds:
                try:
                    ds.backup_state_now(force=True)
                except Exception:
                    ds.mark_state_dirty()
            try:
                ref = app.extensions.get("refresh_analytics")
                if ref:
                    ref([platform])
            except Exception:
                pass
        except ProviderError as error:
            if item.get("mobile") and item.get("return_url"):
                sep = "&" if "?" in item["return_url"] else "?"
                return redirect(item["return_url"] + sep + urlencode({"oauth_error": str(error)}))
            return (escape(str(error)) + " Return to CutVelo and reconnect. No post was made.", 400)
        except (KeyError, requests.RequestException):
            err_msg = "Connection could not be completed. Check your permissions and try again."
            if item.get("mobile") and item.get("return_url"):
                sep = "&" if "?" in item["return_url"] else "?"
                return redirect(item["return_url"] + sep + urlencode({"oauth_error": err_msg}))
            return (
                "Connection could not be completed. Check the developer setup, requested permissions, and eligible channel or Page. Return to CutVelo and reconnect. No post was made.",
                400,
            )
        if item.get("mobile"):
            if item.get("return_url"):
                sep = "&" if "?" in item["return_url"] else "?"
                response = redirect(item["return_url"] + sep + "connected=" + platform)
            else:
                label = escape(platform.title())
                html = (
                    "<!doctype html><html><head><meta charset='utf-8'>"
                    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                    f"<title>{label} Connected — CutVelo</title></head>"
                    "<body style='font-family:-apple-system,system-ui,sans-serif;background:#0b1018;color:#fff;"
                    "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:24px;text-align:center'>"
                    f"<div><h1>{label} Connected</h1>"
                    "<p>Your account is linked to CutVelo. You can close this window and return to the app.</p></div></body></html>"
                )
                response = app.make_response((html, 200, {"Content-Type": "text/html; charset=utf-8"}))
        else:
            response = redirect("/?connected=" + platform)
        response.delete_cookie("relay_oauth_" + state[:12], path="/auth/")
        return response

    @routes.post("/api/connections/<platform>/select")
    def select_platform(platform):
        if platform not in PLATFORMS:
            raise ValueError("Unsupported connection.")
        aid = str((request.get_json(silent=True) or {}).get("id", "")).strip()
        ua = app.extensions.get("user_auth") or {}
        current_user = ua.get("resolve_current_user", lambda: None)()
        if current_user and aid:
            owned = ua.get("owned_account_ids", lambda p, u: set())(platform, current_user["id"])
            if aid not in owned:
                raise ValueError("That account belongs to a different CutVelo user.")
        account = select_platform_account(vault, platform, aid)
        if not account and platform == "instagram":
            choices = vault.get("meta_pages", [])
            account = next((p for p in choices if str(p.get("id")) == aid), None)
            if account:
                upsert_platform_account(vault, "instagram", account, set_active=True)
        if not account:
            raise ValueError(f"Choose one of your connected {platform.title()} accounts.")
        ds = app.config.get("DRIVE_SYNC")
        if ds:
            try:
                ds.backup_state_now(force=True)
            except Exception:
                ds.mark_state_dirty()
        return jsonify(ok=True, active={k: account.get(k, "") for k in ("id", "name", "username")})

    @routes.post("/api/connections/<platform>/disconnect")
    def disconnect(platform):
        if platform not in PLATFORMS:
            raise ValueError("Unsupported connection.")
        body = request.get_json(silent=True) or {}
        aid = str(body.get("id") or "").strip() or None
        ua = app.extensions.get("user_auth") or {}
        current_user = ua.get("resolve_current_user", lambda: None)()
        if current_user:
            owned = ua.get("owned_account_ids", lambda p, u: set())(platform, current_user["id"])
            if aid:
                if aid not in owned:
                    raise ValueError("You can only disconnect accounts linked to your own CutVelo profile.")
                remaining = remove_platform_account(vault, platform, aid)
                ua.get("release_social_account", lambda *a, **k: None)(platform, aid, current_user["id"])
            else:
                remaining = list_platform_accounts(vault, platform)
                for oid in list(owned):
                    remaining = remove_platform_account(vault, platform, oid)
                ua.get("release_social_account", lambda *a, **k: None)(platform, None, current_user["id"])
        else:
            remaining = remove_platform_account(vault, platform, aid)
            ua.get("release_social_account", lambda *a, **k: None)(platform, aid, None)
        if platform == "instagram" and not remaining:
            vault.set("meta_pages", None)
        if not remaining:
            disarm()
        ds = app.config.get("DRIVE_SYNC")
        if ds:
            if hasattr(ds, "mark_explicit_disconnect"):
                ds.mark_explicit_disconnect()
            try:
                ds.backup_state_now(force=True)
            except Exception:
                ds.mark_state_dirty()
        return jsonify(ok=True, remaining=len(remaining))

    @routes.post('/api/connections/limits')
    def check_limits():
        publisher=publisher_factory(vault)
        results={'youtube':{'remaining':None,'note':'Exact project quota is available in Google Cloud Console. Relay does not infer remaining quota from its own uploads.'}}
        if vault.get('instagram',{}).get('id'):
            try:results['instagram']=publisher.instagram_quota()
            except (ProviderError,requests.RequestException):results['instagram']={'remaining':None,'note':'Quota lookup unavailable. Publishing permission was not changed; remaining quota is unknown.'}
        else:results['instagram']={'remaining':None,'note':'Not connected'}
        return jsonify(results=results)

    @routes.post("/api/connections/test")
    def test_connections():
        publisher = publisher_factory(vault)
        results = {}
        for platform in PLATFORMS:
            a = vault.get(platform, {})
            if not a.get("id"):
                results[platform] = "Not connected"
                continue
            try:
                if platform == "youtube":
                    data = decoded(
                        http.get(
                            GOOGLE + "/youtube/v3/channels",
                            params={"mine": "true", "part": "snippet"},
                            headers=publisher.authorization(platform),
                            timeout=(15, 45),
                        ),
                        "YouTube connection",
                    )
                    if a["id"] not in [i["id"] for i in data.get("items", [])]:
                        raise ProviderError("Connected YouTube channel does not match.")
                else:
                    config = vault.get("instagram_config", {})
                    decoded(
                        http.get(
                            META
                            + "/"
                            + config.get("version", META_VERSION)
                            + "/"
                            + a["id"],
                            params={"fields": "id,username"},
                            headers=publisher.authorization(platform),
                            timeout=(15, 45),
                        ),
                        "Instagram connection",
                    )
                results[platform] = "Connected: " + a.get("name", a["id"])
            except ProviderError as exc:
                results[platform]=a.get('name',platform.title())+': '+str(exc)
            except requests.RequestException:
                results[platform]=a.get('name',platform.title())+': Connection check unavailable. Check the network and retry; saved permissions were preserved.' 
        return jsonify(results=results)

    # TikTok Direct Publish API (activates automatically once TIKTOK_CLIENT_KEY & TIKTOK_CLIENT_SECRET are set in Render)
    @routes.get("/api/connections/tiktok/status")
    def tiktok_status():
        ck = os.environ.get("TIKTOK_CLIENT_KEY", "").strip()
        cs = os.environ.get("TIKTOK_CLIENT_SECRET", "").strip()
        tk = vault.get("tiktok") or {}
        ua = app.extensions.get("user_auth") or {}
        current_user = ua.get("resolve_current_user", lambda: None)()
        if current_user and str(tk.get("owner_user_id") or "") != str(current_user.get("id") or ""):
            tk = {}
        return jsonify(
            ok=True,
            configured=bool(ck and cs),
            connected=bool(tk.get("access_token") and tk.get("open_id")),
            account={
                "id": tk.get("open_id", ""),
                "name": tk.get("display_name", ""),
                "username": tk.get("username", ""),
            } if tk.get("open_id") else None,
        )

    @routes.post("/api/connections/tiktok/start")
    def tiktok_start():
        ck = os.environ.get("TIKTOK_CLIENT_KEY", "").strip()
        cs = os.environ.get("TIKTOK_CLIENT_SECRET", "").strip()
        if not (ck and cs):
            return jsonify(
                ok=False,
                configured=False,
                error="TikTok Direct Publish activates once TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET are added in Render Environment. Manual TikTok export works now.",
            ), 501
        body = request.get_json(silent=True) or {}
        raw_ret = str(body.get("return_url") or "").strip()
        return_url = raw_ret if re.match(r"^(?:exp|exps|relay|cutvelo)://", raw_ret, re.I) else ""
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        challenge = hashlib.sha256(verifier.encode()).hexdigest()
        callback = request.host_url.rstrip("/") + "/auth/tiktok/callback"
        ua = app.extensions.get("user_auth") or {}
        current_user = ua.get("resolve_current_user", lambda: None)()
        with lock:
            pending[state] = {
                "platform": "tiktok",
                "binding": "",
                "expires": time.time() + 600,
                "verifier": verifier,
                "callback": callback,
                "mobile": True,
                "return_url": return_url,
                "user_id": str((current_user or {}).get("id") or ""),
                "user_handle": str((current_user or {}).get("handle") or ""),
            }
        url = "https://www.tiktok.com/v2/auth/authorize/?" + urlencode(
            {
                "client_key": ck,
                "scope": "user.info.basic,video.list",
                "response_type": "code",
                "redirect_uri": callback,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return jsonify(ok=True, url=url, callback=callback)

    @routes.get("/auth/tiktok/callback")
    def tiktok_callback():
        state = str(request.args.get("state") or "").strip()
        with lock:
            item = pending.pop(state, None)
        return_url = item.get("return_url", "") if item else ""
        if not item or item.get("platform") != "tiktok" or item["expires"] < time.time():
            if return_url:
                return redirect(return_url + ("&" if "?" in return_url else "?") + urlencode({"oauth_error": "TikTok session expired. Try again."}))
            return ("TikTok session expired. Return to CutVelo and try again.", 400)
        code = str(request.args.get("code") or "").strip()
        if not code or request.args.get("error"):
            err = str(request.args.get("error_description") or request.args.get("error") or "TikTok permission not granted.")
            if return_url:
                return redirect(return_url + ("&" if "?" in return_url else "?") + urlencode({"oauth_error": err}))
            return (escape(err), 400)
        ck = os.environ.get("TIKTOK_CLIENT_KEY", "").strip()
        cs = os.environ.get("TIKTOK_CLIENT_SECRET", "").strip()
        try:
            tok_resp = http.post(
                "https://open.tiktokapis.com/v2/oauth/token/",
                data={
                    "client_key": ck,
                    "client_secret": cs,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": item["callback"],
                    "code_verifier": item["verifier"],
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=(15, 30),
            ).json()
            if not tok_resp.get("access_token"):
                raise ProviderError(tok_resp.get("error_description") or "TikTok token exchange failed.")
            open_id = str(tok_resp.get("open_id") or "")
            display_name = "TikTok Creator"
            try:
                uinfo = http.get(
                    "https://open.tiktokapis.com/v2/user/info/",
                    params={"fields": "open_id,display_name,username"},
                    headers={"Authorization": "Bearer " + tok_resp["access_token"]},
                    timeout=(10, 20),
                ).json()
                u = (uinfo.get("data") or {}).get("user") or {}
                display_name = u.get("display_name") or u.get("username") or display_name
                username = u.get("username") or ""
            except Exception:
                username = ""
            vault.set(
                "tiktok",
                {
                    "open_id": open_id,
                    "display_name": display_name,
                    "username": username,
                    "owner_user_id": item.get("user_id", ""),
                    "access_token": tok_resp["access_token"],
                    "refresh_token": tok_resp.get("refresh_token", ""),
                    "expires_at": time.time() + float(tok_resp.get("expires_in") or 86400),
                },
            )
            ds = app.config.get("DRIVE_SYNC")
            if ds:
                try:
                    ds.backup_state_now(force=True)
                except Exception:
                    ds.mark_state_dirty()
            try:
                ref = app.extensions.get("refresh_analytics")
                if ref:
                    ref(["tiktok"])
            except Exception:
                pass
        except Exception as exc:
            if return_url:
                return redirect(return_url + ("&" if "?" in return_url else "?") + urlencode({"oauth_error": str(exc)}))
            return (escape(str(exc)), 400)
        if return_url:
            return redirect(return_url + ("&" if "?" in return_url else "?") + "connected=tiktok")
        return "<!doctype html><html><body style='background:#0b110d;color:#fff;font-family:system-ui;padding:40px;text-align:center'><h2>TikTok Connected</h2><p>Return to CutVelo.</p></body></html>"

    @routes.post("/api/connections/tiktok/disconnect")
    def tiktok_disconnect():
        tk = vault.get("tiktok") or {}
        ua = app.extensions.get("user_auth") or {}
        current_user = ua.get("resolve_current_user", lambda: None)()
        if current_user and tk.get("open_id") and str(tk.get("owner_user_id") or "") != str(current_user.get("id") or ""):
            raise ValueError("You can only disconnect TikTok accounts linked to your own CutVelo profile.")
        vault.set("tiktok", None)
        ds = app.config.get("DRIVE_SYNC")
        if ds:
            try:
                ds.backup_state_now(force=True)
            except Exception:
                ds.mark_state_dirty()
        return jsonify(ok=True)

    app.register_blueprint(routes)
