"""Read-only, account-scoped analytics for videos recorded in CutVelo."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time

from flask import jsonify, request, send_file
from publisher import (
    GOOGLE,
    META,
    META_VERSION,
    decoded,
    ProviderError,
    list_platform_accounts,
    get_platform_account,
)
from analytics_charts import chart_series


def count(value):
    try:
        number=int(value)
        return number if number>=0 else None
    except (ValueError,TypeError,OverflowError):return None


def install_analytics(app,store,vault,provider_factory):
    pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='cutvelo-analytics')
    app.config['ANALYTICS_POOL']=pool
    guard=threading.Lock();running=set()
    MILESTONES = (1_000, 10_000, 50_000, 100_000, 500_000, 1_000_000)

    with store.connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS analytics_snapshots (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS analytics_history (identity TEXT, observed TEXT, body TEXT NOT NULL, PRIMARY KEY(identity,observed))')
        db.execute(
            '''CREATE TABLE IF NOT EXISTS channel_videos (
                identity TEXT PRIMARY KEY,
                platform TEXT NOT NULL,
                account_id TEXT NOT NULL,
                video_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                published_at TEXT NOT NULL DEFAULT '',
                thumbnail TEXT NOT NULL DEFAULT ''
            )'''
        )
        db.execute('CREATE TABLE IF NOT EXISTS channel_summaries (identity TEXT PRIMARY KEY, body TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS analytics_milestones (identity TEXT PRIMARY KEY, milestone INTEGER NOT NULL, notified_at TEXT NOT NULL)')
        # Retain only the real existing observation, without inventing earlier history.
        for row in db.execute('SELECT id,body FROM analytics_snapshots').fetchall():
            body=json.loads(row['body'])
            if body.get('updated_at') and body.get('metrics') is not None:
                db.execute('INSERT OR IGNORE INTO analytics_history VALUES (?,?,?)',(row['id'],body['updated_at'],row['body']))

    def account_label(acct):
        if not isinstance(acct, dict):
            return ''
        if acct.get('username'):
            return f"@{str(acct['username']).lstrip('@')}"
        return str(acct.get('name') or acct.get('id') or '')

    def _current_owned_ids(platform):
        ua = app.extensions.get('user_auth') or {}
        try:
            user = ua.get('resolve_current_user', lambda: None)()
        except RuntimeError:
            user = None
        if not user:
            return None
        uid = str(user.get('id') or '')
        return ua.get('owned_account_ids', lambda p, u: set())(platform, uid)

    def _tiktok_account():
        tk = vault.get('tiktok') or {}
        if not tk.get('open_id'):
            return None
        ua = app.extensions.get('user_auth') or {}
        try:
            user = ua.get('resolve_current_user', lambda: None)()
        except RuntimeError:
            user = None
        if user and str(tk.get('owner_user_id') or '') != str(user.get('id') or ''):
            return None
        return {
            'id': str(tk.get('open_id') or ''),
            'name': tk.get('display_name') or tk.get('username') or 'TikTok',
            'username': tk.get('username') or '',
            'access_token': tk.get('access_token') or '',
            'refresh_token': tk.get('refresh_token') or '',
            'expires_at': tk.get('expires_at') or 0,
        }

    def connected_accounts(platform):
        if platform not in ('youtube','instagram','tiktok'):raise ValueError('Choose YouTube, Instagram, or TikTok.')
        if platform == 'tiktok':
            tk = _tiktok_account()
            return [tk] if tk else []
        items = [a for a in list_platform_accounts(vault, platform) if a.get('id')]
        owned = _current_owned_ids(platform)
        if owned is not None:
            items = [a for a in items if str(a.get('id') or '') in owned]
        return items

    def selection(platform, account_id=None):
        if platform not in ('youtube','instagram','tiktok'):raise ValueError('Choose YouTube, Instagram, or TikTok.')
        if platform == 'tiktok':
            return _tiktok_account() or {}
        owned = _current_owned_ids(platform)
        want = str(account_id or '').strip()
        if want and want.lower() != 'all':
            if owned is not None and want not in owned:
                return {}
            found = get_platform_account(vault, platform, want)
            if str(found.get('id') or '') == want:
                return found
            return {}
        if owned is not None:
            cur = get_platform_account(vault, platform) or {}
            if str(cur.get('id') or '') in owned:
                return cur
            scoped = connected_accounts(platform)
            return scoped[0] if scoped else {}
        return get_platform_account(vault, platform) or (vault.get(platform) or {})

    def _channel_summary(platform, account_id):
        if not account_id:
            return None
        with store.connect() as db:
            row = db.execute('SELECT body FROM channel_summaries WHERE identity=?', (f"{platform}:{account_id}",)).fetchone()
        return json.loads(row['body']) if row else None

    def rows(platform,account,include_unattributed=True):
        result=[];seen=set()
        acct_id = str(account.get('id') or '')
        acct_lbl = account_label(account)
        for clip in store.clips():
            receipt=clip.get('results',{}).get(platform,{})
            if receipt.get('analytics_hidden'):continue
            id=receipt.get('video_id' if platform=='youtube' else 'media_id')
            receipt_acct = str(receipt.get('account_id') or '')
            if not id or id in seen:continue
            if receipt_acct and receipt_acct != acct_id:continue
            if not receipt_acct and (not include_unattributed or not receipt.get('native_delivery')):continue
            seen.add(id)
            rec_name = str(receipt.get('account_name') or '').strip()
            if platform == 'instagram' and rec_name and not rec_name.startswith('@'):
                rec_name = f"@{rec_name}"
            result.append({'clip_id':clip['id'],'video_id':id,'title':clip['metadata'].get('youtube_title',clip['filename']),
                           'url':receipt.get('url',''),'state':receipt.get('state','unknown'),
                           'submitted_at':clip.get('submitted_at'),'visibility':None,
                           'account_id':receipt_acct or acct_id,
                           'account_name':rec_name or acct_lbl})
        if acct_id:
            with store.connect() as db:
                imported = db.execute(
                    'SELECT video_id,title,url,published_at,thumbnail FROM channel_videos WHERE platform=? AND account_id=? ORDER BY published_at DESC LIMIT 30',
                    (platform, acct_id),
                ).fetchall()
            for r in imported:
                vid = str(r['video_id'] or '')
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                result.append({
                    'clip_id': '',
                    'video_id': vid,
                    'title': r['title'] or ('YouTube Video' if platform == 'youtube' else ('TikTok Video' if platform == 'tiktok' else 'Instagram Reel')),
                    'url': r['url'] or '',
                    'state': 'published',
                    'submitted_at': r['published_at'] or '',
                    'visibility': None,
                    'imported': True,
                    'thumbnail': r['thumbnail'] or '',
                    'account_id': acct_id,
                    'account_name': acct_lbl,
                })
        return result

    def key(platform,account,id):return f"{platform}:{account['id']}:{id}"

    def snapshot(platform,account,id):
        with store.connect() as db:
            row=db.execute('SELECT body FROM analytics_snapshots WHERE id=?',(key(platform,account,id),)).fetchone()
        return json.loads(row['body']) if row else {}

    def _maybe_notify_milestone(platform, account, vid, title, views_val):
        if views_val is None:
            return
        if not store.settings().get('milestone_alerts_enabled', True):
            return
        reached = 0
        for m in MILESTONES:
            if views_val >= m:
                reached = m
        ident = key(platform, account, vid)
        now_iso = datetime.now(timezone.utc).isoformat()
        with store.connect() as db:
            prev = db.execute('SELECT milestone FROM analytics_milestones WHERE identity=?', (ident,)).fetchone()
            if prev is None:
                # Seed baseline (0 if <1K so crossing 1K notifies; current milestone if imported already-viral)
                db.execute('INSERT OR REPLACE INTO analytics_milestones VALUES (?,?,?)', (ident, reached, now_iso))
                return
            prev_m = int(prev['milestone'])
            if reached <= prev_m:
                return
            db.execute('INSERT OR REPLACE INTO analytics_milestones VALUES (?,?,?)', (ident, reached, now_iso))
        try:
            ds = app.config.get('DRIVE_SYNC')
            mgr = getattr(ds, 'campaign_alerts', None) if ds else None
            if mgr and hasattr(mgr, 'send_custom_push'):
                lbl = f"{reached // 1_000_000}M" if reached >= 1_000_000 else f"{reached // 1_000}K"
                plat_name = 'YouTube Shorts' if platform == 'youtube' else ('TikTok' if platform == 'tiktok' else 'Instagram Reels')
                mgr.send_custom_push(
                    f"🔥 Milestone Hit: {lbl} Views!",
                    f"\"{(title or 'Your clip')[:65]}\" just crossed {lbl} views on {plat_name}.",
                    {"type": "milestone", "platform": platform, "video_id": vid, "milestone": reached},
                )
        except Exception:
            pass

    def save(platform,account,id,metrics=None,error='',title=''):
        body=snapshot(platform,account,id)
        now=datetime.now(timezone.utc).isoformat();body.update(last_attempt=now,error=error)
        if metrics is not None:body.update(metrics=metrics,updated_at=now)
        with store.connect() as db:
            db.execute('INSERT OR REPLACE INTO analytics_snapshots VALUES (?,?)',(key(platform,account,id),json.dumps(body)))
            if metrics is not None:db.execute('INSERT OR REPLACE INTO analytics_history VALUES (?,?,?)',(key(platform,account,id),now,json.dumps(body)))
        if metrics is not None and metrics.get('views') is not None:
            _maybe_notify_milestone(platform, account, id, title, metrics.get('views'))

    def _discover_youtube_channel(publisher, headers, account):
        """Pull channel stats + latest 25 existing uploads from the connected YouTube channel."""
        discovered = []
        acct_id = str(account.get('id') or '')
        try:
            ch_data = decoded(
                publisher.session.get(
                    GOOGLE + '/youtube/v3/channels',
                    params={'part': 'contentDetails,statistics,snippet', 'mine': 'true'},
                    headers=headers,
                    timeout=(10, 30),
                ),
                'YouTube channel stats',
            )
            ch_items = ch_data.get('items') or []
            if not ch_items:
                return discovered
            ch = ch_items[0]
            stats = ch.get('statistics') or {}
            summary = {
                'subscribers': count(stats.get('subscriberCount')),
                'channel_views': count(stats.get('viewCount')),
                'video_count': count(stats.get('videoCount')),
                'title': (ch.get('snippet') or {}).get('title') or account.get('name') or '',
                'updated_at': datetime.now(timezone.utc).isoformat(),
            }
            with store.connect() as db:
                db.execute(
                    'INSERT OR REPLACE INTO channel_summaries VALUES (?,?)',
                    (f"youtube:{acct_id}", json.dumps(summary)),
                )
            uploads_pl = ((ch.get('contentDetails') or {}).get('relatedPlaylists') or {}).get('uploads')
            if uploads_pl:
                pl_data = decoded(
                    publisher.session.get(
                        GOOGLE + '/youtube/v3/playlistItems',
                        params={'part': 'snippet,contentDetails', 'playlistId': uploads_pl, 'maxResults': 25},
                        headers=headers,
                        timeout=(10, 30),
                    ),
                    'YouTube channel uploads',
                )
                with store.connect() as db:
                    for it in pl_data.get('items') or []:
                        snip = it.get('snippet') or {}
                        cd = it.get('contentDetails') or {}
                        vid = str(cd.get('videoId') or (snip.get('resourceId') or {}).get('videoId') or '').strip()
                        if not vid:
                            continue
                        title = str(snip.get('title') or 'YouTube Video').strip()
                        pub_at = str(cd.get('videoPublishedAt') or snip.get('publishedAt') or '').strip()
                        thumbs = snip.get('thumbnails') or {}
                        thumb = (thumbs.get('medium') or thumbs.get('default') or {}).get('url') or ''
                        url = f"https://www.youtube.com/watch?v={vid}"
                        db.execute(
                            'INSERT OR REPLACE INTO channel_videos VALUES (?,?,?,?,?,?,?,?)',
                            (f"youtube:{acct_id}:{vid}", 'youtube', acct_id, vid, title, url, pub_at, thumb),
                        )
                        discovered.append({'video_id': vid, 'title': title, 'url': url, 'submitted_at': pub_at})
        except Exception:
            pass
        return discovered

    def _discover_instagram_media(publisher, headers, insight_headers, base, account):
        """Pull latest 25 existing Instagram posts/Reels + stats from the connected IG Business account."""
        acct_id = str(account.get('id') or '')
        discovered = []
        try:
            acct_info = decoded(
                publisher.session.get(
                    base + '/' + acct_id,
                    params={'fields': 'id,username,followers_count,media_count'},
                    headers=headers,
                    timeout=(10, 20),
                ),
                'Instagram profile stats',
            )
            summary = {
                'subscribers': count(acct_info.get('followers_count')),
                'video_count': count(acct_info.get('media_count')),
                'title': acct_info.get('username') or account.get('username') or account.get('name') or '',
                'updated_at': datetime.now(timezone.utc).isoformat(),
            }
            with store.connect() as db:
                db.execute(
                    'INSERT OR REPLACE INTO channel_summaries VALUES (?,?)',
                    (f"instagram:{acct_id}", json.dumps(summary)),
                )
        except Exception:
            pass
        try:
            med_data = decoded(
                publisher.session.get(
                    base + '/' + acct_id + '/media',
                    params={'fields': 'id,caption,media_type,permalink,timestamp,like_count,comments_count,thumbnail_url', 'limit': 25},
                    headers=headers,
                    timeout=(10, 30),
                ),
                'Instagram recent media',
            )
            with store.connect() as db:
                for m in med_data.get('data') or []:
                    mid = str(m.get('id') or '').strip()
                    if not mid:
                        continue
                    cap = str(m.get('caption') or '').strip()
                    first_line = cap.splitlines()[0][:80] if cap else 'Instagram Reel'
                    permalink = str(m.get('permalink') or '').strip()
                    ts = str(m.get('timestamp') or '').strip()
                    thumb = str(m.get('thumbnail_url') or '').strip()
                    db.execute(
                        'INSERT OR REPLACE INTO channel_videos VALUES (?,?,?,?,?,?,?,?)',
                        (f"instagram:{acct_id}:{mid}", 'instagram', acct_id, mid, first_line, permalink, ts, thumb),
                    )
                    discovered.append({'video_id': mid, 'title': first_line, 'like_count': m.get('like_count'), 'comments_count': m.get('comments_count'), 'timestamp': ts})
        except Exception:
            pass
        return discovered

    def _tiktok_access_token(publisher, account):
        """Return a valid TikTok Display API access token, refreshing if expired."""
        tk = vault.get('tiktok') or {}
        tok = str(tk.get('access_token') or account.get('access_token') or '').strip()
        exp = float(tk.get('expires_at') or account.get('expires_at') or 0)
        ref = str(tk.get('refresh_token') or account.get('refresh_token') or '').strip()
        ck = (os.environ.get('TIKTOK_CLIENT_KEY') or '').strip()
        cs = (os.environ.get('TIKTOK_CLIENT_SECRET') or '').strip()
        if tok and (exp <= 0 or time.time() < exp - 120):
            return tok
        if ref and ck and cs:
            try:
                resp = publisher.session.post(
                    'https://open.tiktokapis.com/v2/oauth/token/',
                    data={
                        'client_key': ck,
                        'client_secret': cs,
                        'grant_type': 'refresh_token',
                        'refresh_token': ref,
                    },
                    headers={'Content-Type': 'application/x-www-form-urlencoded'},
                    timeout=(10, 20),
                )
                body = resp.json() if resp.content else {}
                new_tok = str(body.get('access_token') or '').strip()
                if new_tok:
                    updated = dict(tk)
                    updated['access_token'] = new_tok
                    if body.get('refresh_token'):
                        updated['refresh_token'] = body['refresh_token']
                    updated['expires_at'] = int(time.time()) + int(body.get('expires_in') or 86400)
                    vault.set('tiktok', updated)
                    return new_tok
            except Exception:
                pass
        if not tok:
            raise ProviderError('TikTok session expired. Reconnect your TikTok account.')
        return tok

    def _discover_tiktok_videos(publisher, account):
        """Pull profile stats + latest 20 videos & views/likes/comments/shares via TikTok Display API (read-only)."""
        acct_id = str(account.get('id') or '')
        tok = _tiktok_access_token(publisher, account)
        tt_headers = {'Authorization': f'Bearer {tok}'}
        try:
            u_resp = publisher.session.get(
                'https://open.tiktokapis.com/v2/user/info/',
                params={'fields': 'open_id,display_name,username,follower_count,likes_count,video_count'},
                headers=tt_headers,
                timeout=(10, 20),
            )
            u_json = u_resp.json() if u_resp.content else {}
            u_data = (u_json.get('data') or {}).get('user') or {}
            if u_data:
                summary = {
                    'subscribers': count(u_data.get('follower_count')),
                    'likes_total': count(u_data.get('likes_count')),
                    'video_count': count(u_data.get('video_count')),
                    'title': u_data.get('display_name') or u_data.get('username') or account.get('name') or 'TikTok',
                    'updated_at': datetime.now(timezone.utc).isoformat(),
                }
                with store.connect() as db:
                    db.execute(
                        'INSERT OR REPLACE INTO channel_summaries VALUES (?,?)',
                        (f"tiktok:{acct_id}", json.dumps(summary)),
                    )
                tk = vault.get('tiktok') or {}
                if tk.get('open_id') == acct_id:
                    changed = False
                    if u_data.get('display_name') and u_data.get('display_name') != tk.get('display_name'):
                        tk['display_name'] = u_data['display_name']
                        changed = True
                    if u_data.get('username') and u_data.get('username') != tk.get('username'):
                        tk['username'] = u_data['username']
                        changed = True
                    if changed:
                        vault.set('tiktok', tk)
        except Exception:
            pass

        v_resp = publisher.session.post(
            'https://open.tiktokapis.com/v2/video/list/',
            params={'fields': 'id,title,video_description,share_url,cover_image_url,create_time,view_count,like_count,comment_count,share_count'},
            json={'max_count': 20},
            headers={**tt_headers, 'Content-Type': 'application/json'},
            timeout=(10, 30),
        )
        v_json = v_resp.json() if v_resp.content else {}
        err_obj = v_json.get('error') or {}
        if v_resp.status_code >= 400 or (err_obj.get('code') and err_obj.get('code') != 'ok'):
            msg = err_obj.get('message') or f'TikTok API returned {v_resp.status_code}'
            raise ProviderError(f'TikTok analytics error: {msg}')

        videos = (v_json.get('data') or {}).get('videos') or []
        with store.connect() as db:
            for v in videos:
                vid = str(v.get('id') or '').strip()
                if not vid:
                    continue
                raw_title = str(v.get('title') or v.get('video_description') or '').strip()
                title = raw_title.splitlines()[0][:80] if raw_title else 'TikTok Video'
                share_url = str(v.get('share_url') or '').strip()
                thumb = str(v.get('cover_image_url') or '').strip()
                ct = v.get('create_time')
                pub_at = ''
                if ct:
                    try:
                        pub_at = datetime.fromtimestamp(int(ct), tz=timezone.utc).isoformat()
                    except Exception:
                        pub_at = str(ct)
                db.execute(
                    'INSERT OR REPLACE INTO channel_videos VALUES (?,?,?,?,?,?,?,?)',
                    (f"tiktok:{acct_id}:{vid}", 'tiktok', acct_id, vid, title, share_url, pub_at, thumb),
                )
        for v in videos:
            vid = str(v.get('id') or '').strip()
            if not vid:
                continue
            raw_title = str(v.get('title') or v.get('video_description') or '').strip()
            title = raw_title.splitlines()[0][:80] if raw_title else 'TikTok Video'
            save(
                'tiktok',
                account,
                vid,
                {
                    'views': count(v.get('view_count')),
                    'likes': count(v.get('like_count')),
                    'comments': count(v.get('comment_count')),
                    'shares': count(v.get('share_count')),
                },
                title=title,
            )

    def fetch(platform,account,items):
        publisher=provider_factory(vault)
        if platform=='tiktok':
            _discover_tiktok_videos(publisher, account)
            return
        headers=publisher.authorization(platform,account_id=account.get('id'))
        if platform=='youtube':
            discovered = _discover_youtube_channel(publisher, headers, account)
            merged = list(items)
            seen_v = {i['video_id'] for i in merged}
            for d in discovered:
                if d['video_id'] not in seen_v:
                    seen_v.add(d['video_id'])
                    merged.append(d)
            for offset in range(0,len(merged),50):
                batch=merged[offset:offset+50]
                if not batch:
                    continue
                data=decoded(publisher.session.get(GOOGLE+'/youtube/v3/videos',params={'part':'statistics,status,snippet','id':','.join(i['video_id'] for i in batch)},headers=headers,timeout=(10,30)),'YouTube analytics')
                found={v['id']:v for v in data.get('items',[])}
                for item in batch:
                    v=found.get(item['video_id'])
                    if not v:
                        save(platform,account,item['video_id'],error='Video not returned. It may be deleted, unavailable or outside this account’s access.');continue
                    stats=v.get('statistics',{})
                    v_title = (v.get('snippet') or {}).get('title') or item.get('title') or ''
                    save(platform,account,item['video_id'],{'views':count(stats.get('viewCount')),'likes':count(stats.get('likeCount')),
                         'comments':count(stats.get('commentCount')),'visibility':v.get('status',{}).get('privacyStatus')}, title=v_title)
        else:
            config=vault.get('instagram_config',{})
            base=META+'/'+config.get('version',META_VERSION)
            auto_tok = (vault.get(f"auto:instagram:{account.get('id')}") or {}).get('access_token')
            insight_headers = {'Authorization': 'Bearer ' + auto_tok} if auto_tok else headers
            discovered = _discover_instagram_media(publisher, headers, insight_headers, base, account)
            merged = list(items)
            seen_v = {i['video_id'] for i in merged}
            for d in discovered:
                if d['video_id'] not in seen_v:
                    seen_v.add(d['video_id'])
                    merged.append(d)
            for item in merged:
                try:
                    if 'like_count' in item and 'comments_count' in item:
                        data = item
                    else:
                        data=decoded(publisher.session.get(base+'/'+item['video_id'],params={'fields':'id,like_count,comments_count,timestamp'},headers=headers,timeout=(10,30)),'Instagram analytics')
                    views_val = None
                    for metric_name in ('views', 'plays'):
                        try:
                            ins = decoded(
                                publisher.session.get(
                                    base + '/' + item['video_id'] + '/insights',
                                    params={'metric': metric_name},
                                    headers=insight_headers,
                                    timeout=(10, 20),
                                ),
                                'Instagram Insights',
                            )
                            rows_ins = ins.get('data') or []
                            if rows_ins:
                                first = rows_ins[0]
                                raw_v = (
                                    first.get('total_value', {}).get('value')
                                    if isinstance(first.get('total_value'), dict) and 'value' in first.get('total_value', {})
                                    else (first.get('values') or [{}])[0].get('value')
                                )
                                parsed_v = count(raw_v)
                                if parsed_v is not None:
                                    views_val = parsed_v
                                    break
                        except Exception:
                            continue
                    save(platform,account,item['video_id'],{'views':views_val,'likes':count(data.get('like_count')),
                         'comments':count(data.get('comments_count')),'published_at':data.get('timestamp')}, title=item.get('title') or '')
                except Exception as exc:
                    save(platform,account,item['video_id'],error=str(exc) if isinstance(exc,ProviderError) else 'Instagram connection interrupted. Refresh to try again.')

    def work(platform,account,items):
        try:
            fetch(platform,account,items)
            try:
                from account_content_profiles import sync_learned_account_profiles
                sync_learned_account_profiles(store, vault)
            except Exception:
                pass
        except Exception as exc:
            error=str(exc) if isinstance(exc,ProviderError) else 'Connection interrupted. Refresh to try again.'
            for item in items:save(platform,account,item['video_id'],error=error)
        finally:
            with guard:running.discard((platform,account['id']))

    def hydrate_items(platform, account, include_unattributed=True):
        items = rows(platform, account, include_unattributed=include_unattributed) if account.get('id') else []
        auto_views = {}
        if account.get('id'):
            try:
                with store.connect() as db:
                    for row in db.execute('SELECT video,body FROM auto_videos WHERE channel=?',(f"{platform}:{account['id']}",)):
                        body=json.loads(row['body'])
                        auto_views[row['video']]=body.get('metrics') or {}
            except Exception:
                pass
        for item in items:
            item.update(snapshot(platform,account,item['video_id']))
            av=auto_views.get(item['video_id'])
            if av:
                m=dict(item.get('metrics') or {})
                for k in ('views','likes','comments'):
                    if m.get(k) is None and av.get(k) is not None:
                        m[k]=av[k]
                if m:
                    item['metrics']=m
        return items

    @app.get('/api/analytics/<platform>')
    def analytics_state(platform):
        req_aid = str(request.args.get('account_id') or '').strip()
        all_accts = connected_accounts(platform)
        active_acct = selection(platform)
        active_id = str(active_acct.get('id') or '')
        public_accts = [
            {
                'id': str(a.get('id') or ''),
                'name': a.get('name', ''),
                'username': a.get('username', ''),
                'connected': bool(a.get('access_token')),
                'active': str(a.get('id') or '') == active_id,
            }
            for a in all_accts
        ]

        channel_stats = None
        if req_aid.lower() == 'all' and len(all_accts) > 1:
            items = []
            seen_ids = set()
            for a in all_accts:
                is_default = str(a.get('id') or '') == active_id
                for it in hydrate_items(platform, a, include_unattributed=is_default):
                    dedupe_key = (it['clip_id'], it['video_id'])
                    if dedupe_key in seen_ids:
                        continue
                    seen_ids.add(dedupe_key)
                    items.append(it)
            items.sort(key=lambda x: str(x.get('submitted_at') or ''), reverse=True)
            with guard:
                refreshing = any((platform, a.get('id')) in running for a in all_accts)
            connected = any(bool(a.get('access_token')) for a in all_accts)
            account_out = {
                'id': 'all',
                'name': f"All {len(all_accts)} {'Channels' if platform == 'youtube' else 'Accounts'}",
                'username': '',
            }
            selected_account_id = 'all'
        else:
            account = selection(platform, None if req_aid.lower() == 'all' else (req_aid or None))
            is_default = str(account.get('id') or '') == active_id
            items = hydrate_items(platform, account, include_unattributed=is_default)
            channel_stats = _channel_summary(platform, str(account.get('id') or ''))
            with guard:
                refreshing = (platform, account.get('id')) in running
            connected = bool(account.get('access_token'))
            account_out = {k: account.get(k, '') for k in ('id', 'name', 'username')}
            selected_account_id = str(account.get('id') or '')

        if connected and not refreshing and (
            (not items and channel_stats is None)
            or (items and all(not i.get('last_attempt') for i in items))
        ):
            if trigger_refresh([platform]):
                refreshing = True

        metrics={}
        for metric in ('views','likes','comments'):
            available=[i.get('metrics',{}).get(metric) for i in items]
            known=[v for v in available if v is not None]
            metrics[metric]={'value':sum(known) if known else None,'covered':len(known),'total':len(items)}
        saved_rpm = float(store.settings().get('analytics_rpm', 1.50) or 1.50)
        total_v = int((metrics.get('views') or {}).get('value') or 0)
        earnings = {
            'rpm': round(saved_rpm, 2),
            'estimated_usd': round((total_v / 1000.0) * saved_rpm, 2),
            'views': total_v,
        }
        return jsonify(account=account_out,accounts=public_accts,selected_account_id=selected_account_id,connected=connected,
                       videos=items,totals=metrics,channel_stats=channel_stats,earnings=earnings,refreshing=refreshing,
                       scope='Includes both CutVelo uploads and recent videos synced directly from your connected channel.',
                       limitations=('Watch time and retention require YouTube Studio Analytics.' if platform=='youtube' else
                                    ('Views, likes, comments and shares sync via TikTok Display API (read-only; direct posting to TikTok is not supported).' if platform=='tiktok' else
                                     'Views and reach use Instagram Insights; likes and comments sync directly from your connected Instagram account.')))

    def trigger_refresh(platforms=None):
        """Queue a non-blocking analytics refresh for connected platforms (also imports existing channel videos)."""
        targets=list(platforms) if platforms else ['youtube','instagram','tiktok']
        triggered=[]
        for platform in targets:
            if platform not in ('youtube','instagram','tiktok'):continue
            for account in connected_accounts(platform):
                if not account.get('access_token') or not account.get('id'):continue
                items=rows(platform,account)
                identity=(platform,account['id'])
                with guard:
                    if identity in running:continue
                    running.add(identity)
                try:
                    pool.submit(work,platform,account,items)
                    if platform not in triggered:
                        triggered.append(platform)
                except Exception:
                    with guard:running.discard(identity)
        return triggered

    app.extensions['refresh_analytics']=trigger_refresh

    @app.post('/api/analytics/<platform>/refresh')
    def refresh_analytics(platform):
        body = request.get_json(silent=True) or {}
        req_aid = str(request.args.get('account_id') or body.get('account_id') or '').strip()
        if req_aid.lower() == 'all':
            accts = [a for a in connected_accounts(platform) if a.get('access_token')]
            if not accts:
                raise ValueError('Connect this account first.')
            queued = 0
            for account in accts:
                items = rows(platform, account)
                with guard:
                    identity = (platform, account['id'])
                    if identity in running:
                        queued += 1
                        continue
                    running.add(identity)
                pool.submit(work, platform, account, items)
                queued += 1
            return jsonify(ok=True), 202 if queued else 200
        account=selection(platform, req_aid or None)
        if not account.get('access_token'):raise ValueError('Connect this account first.')
        items=rows(platform,account)
        with guard:
            identity=(platform,account['id'])
            if identity in running:return jsonify(ok=True),202
            running.add(identity)
        pool.submit(work,platform,account,items)
        return jsonify(ok=True),202

    @app.get('/api/analytics/<platform>/chart')
    def analytics_chart(platform):
        req_aid = str(request.args.get('account_id') or '').strip()
        account=selection(platform, req_aid or None);items=rows(platform,account) if account.get('id') else [];history={}
        with store.connect() as db:
            for item in items:
                history[item['video_id']]=[json.loads(r['body']) for r in db.execute('SELECT body FROM analytics_history WHERE identity=? ORDER BY observed',(key(platform,account,item['video_id']),))]
        return jsonify(chart_series(items,history,request.args))

    @app.post('/api/analytics/<platform>/delete')
    def delete_analytics_item(platform):
        if platform not in ('youtube','instagram','tiktok'):
            raise ValueError('Choose YouTube, Instagram, or TikTok.')
        body=request.get_json(silent=True) or {}
        clip_id=str(body.get('clip_id') or '').strip()
        video_id=str(body.get('video_id') or '').strip()
        reset_for_repost=bool(body.get('reset_for_repost',True))
        if not clip_id and not video_id:
            raise ValueError('Provide clip_id or video_id to remove.')
        account=selection(platform)
        id_field='video_id' if platform in ('youtube','tiktok') else 'media_id'

        target_clip=store.get(clip_id) if clip_id else None
        if not target_clip and video_id:
            for c in store.clips():
                rec=(c.get('results') or {}).get(platform) or {}
                if str(rec.get(id_field) or '')==video_id:
                    target_clip=c
                    break

        acct_ids=set()
        if account.get('id'):
            acct_ids.add(str(account['id']))
        if target_clip:
            rec=(target_clip.get('results') or {}).get(platform) or {}
            if not video_id:
                video_id=str(rec.get(id_field) or '').strip()
            if rec.get('account_id'):
                acct_ids.add(str(rec['account_id']))

        # Delete stored snapshots, history, and automatic-analytics rows for this video
        owned = _current_owned_ids(platform)
        if platform == 'tiktok' and owned is not None:
            owned = {str(account['id'])} if account.get('id') else set()
        if owned is not None:
            acct_ids = {aid for aid in acct_ids if aid in owned}
            if not acct_ids:
                raise ValueError('You can only remove analytics items from your own connected account.')
        if video_id:
            with store.connect() as db:
                for aid in (acct_ids or {''}):
                    if aid:
                        snap_key=f"{platform}:{aid}:{video_id}"
                        db.execute('DELETE FROM analytics_snapshots WHERE id=?',(snap_key,))
                        db.execute('DELETE FROM analytics_history WHERE identity=?',(snap_key,))
                        db.execute('DELETE FROM channel_videos WHERE platform=? AND account_id=? AND video_id=?',(platform,aid,video_id))
                        try:
                            db.execute('DELETE FROM auto_videos WHERE channel=? AND video=?',(f"{platform}:{aid}",video_id))
                        except Exception:
                            pass
                if owned is None:
                    # Owner mode: also sweep any snapshot matching platform:*:video_id in case account switched
                    db.execute('DELETE FROM analytics_snapshots WHERE id LIKE ?',(f"{platform}:%:{video_id}",))
                    db.execute('DELETE FROM analytics_history WHERE identity LIKE ?',(f"{platform}:%:{video_id}",))
                    db.execute('DELETE FROM channel_videos WHERE platform=? AND video_id=?',(platform,video_id))

        if target_clip:
            results=dict(target_clip.get('results') or {})
            if reset_for_repost:
                results.pop(platform,None)
                target_clip['results']=results
                delivery=dict(target_clip.get('delivery') or {})
                delivery.pop(platform,None)
                if platform=='instagram':
                    delivery.pop('auto_ig_fired_at',None)
                    delivery.pop('auto_ig',None)
                    delivery.pop('slot_at',None)
                target_clip['delivery']=delivery
                other_live=any(
                    isinstance(v,dict) and str(v.get('state') or '').lower() in ('published','complete','uploaded_private','uploaded_unlisted','processing','uploading','submitting')
                    for p,v in results.items()
                )
                if not other_live:
                    target_clip['state']='ready'
                    target_clip['error']=''
                    target_clip.pop('submitted_at',None)
            else:
                rec=dict(results.get(platform) or {})
                rec['analytics_hidden']=True
                results[platform]=rec
                target_clip['results']=results
            store.save(target_clip)
            ds=app.config.get('DRIVE_SYNC')
            if ds:
                ds.mark_state_dirty()

        return jsonify(ok=True,deleted=True,reset_for_repost=reset_for_repost,clip_id=target_clip['id'] if target_clip else clip_id,video_id=video_id)

    @app.get('/analytics')
    def analytics_page():return send_file(Path(__file__).parent/'static'/'index.html')
