"""Read-only, account-scoped analytics for videos recorded in Relay."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import threading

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
    pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='relay-analytics')
    app.config['ANALYTICS_POOL']=pool
    guard=threading.Lock();running=set()
    with store.connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS analytics_snapshots (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS analytics_history (identity TEXT, observed TEXT, body TEXT NOT NULL, PRIMARY KEY(identity,observed))')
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

    def connected_accounts(platform):
        if platform not in ('youtube','instagram'):raise ValueError('Choose YouTube or Instagram.')
        items = [a for a in list_platform_accounts(vault, platform) if a.get('id')]
        owned = _current_owned_ids(platform)
        if owned is not None:
            items = [a for a in items if str(a.get('id') or '') in owned]
        return items

    def selection(platform, account_id=None):
        if platform not in ('youtube','instagram'):raise ValueError('Choose YouTube or Instagram.')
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
        return result

    def key(platform,account,id):return f"{platform}:{account['id']}:{id}"

    def snapshot(platform,account,id):
        with store.connect() as db:
            row=db.execute('SELECT body FROM analytics_snapshots WHERE id=?',(key(platform,account,id),)).fetchone()
        return json.loads(row['body']) if row else {}

    def save(platform,account,id,metrics=None,error=''):
        body=snapshot(platform,account,id)
        now=datetime.now(timezone.utc).isoformat();body.update(last_attempt=now,error=error)
        if metrics is not None:body.update(metrics=metrics,updated_at=now)
        with store.connect() as db:
            db.execute('INSERT OR REPLACE INTO analytics_snapshots VALUES (?,?)',(key(platform,account,id),json.dumps(body)))
            if metrics is not None:db.execute('INSERT OR REPLACE INTO analytics_history VALUES (?,?,?)',(key(platform,account,id),now,json.dumps(body)))

    def fetch(platform,account,items):
        publisher=provider_factory(vault)
        headers=publisher.authorization(platform,account_id=account.get('id'))
        if platform=='youtube':
            for offset in range(0,len(items),50):
                batch=items[offset:offset+50]
                data=decoded(publisher.session.get(GOOGLE+'/youtube/v3/videos',params={'part':'statistics,status','id':','.join(i['video_id'] for i in batch)},headers=headers,timeout=(10,30)),'YouTube analytics')
                found={v['id']:v for v in data.get('items',[])}
                for item in batch:
                    v=found.get(item['video_id'])
                    if not v:
                        save(platform,account,item['video_id'],error='Video not returned. It may be deleted, unavailable or outside this account’s access.');continue
                    stats=v.get('statistics',{})
                    save(platform,account,item['video_id'],{'views':count(stats.get('viewCount')),'likes':count(stats.get('likeCount')),
                         'comments':count(stats.get('commentCount')),'visibility':v.get('status',{}).get('privacyStatus')})
        else:
            config=vault.get('instagram_config',{})
            base=META+'/'+config.get('version',META_VERSION)
            auto_tok = (vault.get(f"auto:instagram:{account.get('id')}") or {}).get('access_token')
            insight_headers = {'Authorization': 'Bearer ' + auto_tok} if auto_tok else headers
            for item in items:
                try:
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
                         'comments':count(data.get('comments_count')),'published_at':data.get('timestamp')})
                except Exception as exc:
                    save(platform,account,item['video_id'],error=str(exc) if isinstance(exc,ProviderError) else 'Instagram connection interrupted. Refresh to try again.')

    def work(platform,account,items):
        try:fetch(platform,account,items)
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
            with guard:
                refreshing = (platform, account.get('id')) in running
            connected = bool(account.get('access_token'))
            account_out = {k: account.get(k, '') for k in ('id', 'name', 'username')}
            selected_account_id = str(account.get('id') or '')

        if connected and items and not refreshing and all(not i.get('last_attempt') for i in items):
            if trigger_refresh([platform]):
                refreshing = True

        metrics={}
        for metric in ('views','likes','comments'):
            available=[i.get('metrics',{}).get(metric) for i in items]
            known=[v for v in available if v is not None]
            metrics[metric]={'value':sum(known) if known else None,'covered':len(known),'total':len(items)}
        return jsonify(account=account_out,accounts=public_accts,selected_account_id=selected_account_id,connected=connected,
                       videos=items,totals=metrics,refreshing=refreshing,
                       scope='Only videos posted through Relay to this connected account; figures are cumulative snapshots, not channel totals.',
                       limitations=('Watch time and retention need a separate YouTube Analytics connection. These counts do not supply training labels for Engagement Lab.' if platform=='youtube' else
                                    'Views, reach, shares, saves and watch time use Instagram Insights when authorized in Automatic Analytics; likes and comments use the publishing connection.'))

    def trigger_refresh(platforms=None):
        """Queue a non-blocking analytics refresh for one or both connected platforms (used after uploads)."""
        targets=list(platforms) if platforms else ['youtube','instagram']
        triggered=[]
        for platform in targets:
            if platform not in ('youtube','instagram'):continue
            for account in connected_accounts(platform):
                if not account.get('access_token') or not account.get('id'):continue
                items=rows(platform,account)
                if not items:continue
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
                raise ValueError('Connect this account in Connections first.')
            queued = 0
            for account in accts:
                items = rows(platform, account)
                if not items:
                    continue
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
        if not account.get('access_token'):raise ValueError('Connect this account in Connections first.')
        items=rows(platform,account)
        if not items:return jsonify(ok=True),200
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
        if platform not in ('youtube','instagram'):
            raise ValueError('Choose YouTube or Instagram.')
        body=request.get_json(silent=True) or {}
        clip_id=str(body.get('clip_id') or '').strip()
        video_id=str(body.get('video_id') or '').strip()
        reset_for_repost=bool(body.get('reset_for_repost',True))
        if not clip_id and not video_id:
            raise ValueError('Provide clip_id or video_id to remove.')
        account=selection(platform)
        id_field='video_id' if platform=='youtube' else 'media_id'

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
        if video_id:
            with store.connect() as db:
                for aid in (acct_ids or {''}):
                    if aid:
                        snap_key=f"{platform}:{aid}:{video_id}"
                        db.execute('DELETE FROM analytics_snapshots WHERE id=?',(snap_key,))
                        db.execute('DELETE FROM analytics_history WHERE identity=?',(snap_key,))
                        try:
                            db.execute('DELETE FROM auto_videos WHERE channel=? AND video=?',(f"{platform}:{aid}",video_id))
                        except Exception:
                            pass
                # Also sweep any snapshot matching platform:*:video_id in case account switched
                db.execute('DELETE FROM analytics_snapshots WHERE id LIKE ?',(f"{platform}:%:{video_id}",))
                db.execute('DELETE FROM analytics_history WHERE identity LIKE ?',(f"{platform}:%:{video_id}",))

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
