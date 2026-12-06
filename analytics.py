"""Read-only, account-scoped analytics for videos recorded in Relay."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import threading

from flask import jsonify, request, send_file
from publisher import GOOGLE, META, META_VERSION, decoded, ProviderError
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

    def selection(platform):
        if platform not in ('youtube','instagram'):raise ValueError('Choose YouTube or Instagram.')
        return vault.get(platform) or {}

    def rows(platform,account):
        result=[];seen=set()
        for clip in store.clips():
            receipt=clip.get('results',{}).get(platform,{})
            id=receipt.get('video_id' if platform=='youtube' else 'media_id')
            receipt_acct = receipt.get('account_id') or ''
            if not id or id in seen:continue
            if receipt_acct and receipt_acct != account.get('id'):continue
            if not receipt_acct and not receipt.get('native_delivery'):continue
            seen.add(id)
            result.append({'clip_id':clip['id'],'video_id':id,'title':clip['metadata'].get('youtube_title',clip['filename']),
                           'url':receipt.get('url',''),'state':receipt.get('state','unknown'),
                           'submitted_at':clip.get('submitted_at'),'visibility':None})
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
            for item in items:
                try:
                    data=decoded(publisher.session.get(base+'/'+item['video_id'],params={'fields':'id,like_count,comments_count,timestamp'},headers=headers,timeout=(10,30)),'Instagram analytics')
                    save(platform,account,item['video_id'],{'views':None,'likes':count(data.get('like_count')),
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

    @app.get('/api/analytics/<platform>')
    def analytics_state(platform):
        account=selection(platform)
        items=rows(platform,account) if account.get('id') else []
        auto_views={}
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
        metrics={}
        for metric in ('views','likes','comments'):
            available=[i.get('metrics',{}).get(metric) for i in items]
            known=[v for v in available if v is not None]
            metrics[metric]={'value':sum(known) if known else None,'covered':len(known),'total':len(items)}
        with guard:refreshing=(platform,account.get('id')) in running
        return jsonify(account={k:account.get(k,'') for k in ('id','name','username')},connected=bool(account.get('access_token')),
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
            account=vault.get(platform) or {}
            if not account.get('access_token') or not account.get('id'):continue
            items=rows(platform,account)
            if not items:continue
            identity=(platform,account['id'])
            with guard:
                if identity in running:continue
                running.add(identity)
            try:
                pool.submit(work,platform,account,items)
                triggered.append(platform)
            except Exception:
                with guard:running.discard(identity)
        return triggered

    app.extensions['refresh_analytics']=trigger_refresh

    @app.post('/api/analytics/<platform>/refresh')
    def refresh_analytics(platform):
        account=selection(platform)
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
        account=selection(platform);items=rows(platform,account) if account.get('id') else [];history={}
        with store.connect() as db:
            for item in items:
                history[item['video_id']]=[json.loads(r['body']) for r in db.execute('SELECT body FROM analytics_history WHERE identity=? ORDER BY observed',(key(platform,account,item['video_id']),))]
        return jsonify(chart_series(items,history,request.args))

    @app.get('/analytics')
    def analytics_page():return send_file(Path(__file__).parent/'static'/'analytics.html')
