"""Channel-isolated automatic analytics. Tokens remain in the encrypted vault."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlsplit

from flask import abort, jsonify, redirect, request, send_file
from analytics import count
from analytics_charts import chart_series, video_growth_series
from publisher import GOOGLE, META, META_VERSION, decoded, ProviderError

YT_ANALYTICS_SCOPE='https://www.googleapis.com/auth/yt-analytics.readonly'
YT_SCOPES=['https://www.googleapis.com/auth/youtube.readonly',YT_ANALYTICS_SCOPE]
IG_SCOPES=['pages_show_list','pages_read_engagement','instagram_basic','instagram_manage_insights']


class AnalyticsTimer:
    """Persistent hourly dispatch, driven by CutVelo's existing scheduler."""
    def __init__(self,store,enqueue,clock=lambda:datetime.now(timezone.utc)):
        self.store=store;self.enqueue=enqueue;self.clock=clock
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS auto_timer (id INTEGER PRIMARY KEY, next_due TEXT NOT NULL)')
            db.execute('INSERT OR IGNORE INTO auto_timer VALUES (1,?)',(clock().isoformat(),))

    def next_due(self):
        with self.store.connect() as db:
            return db.execute('SELECT next_due FROM auto_timer WHERE id=1').fetchone()['next_due']

    def tick(self):
        # A transaction reserves one dispatch across simultaneous scheduler ticks.
        # Missed hours collapse into one refresh after reopening CutVelo.
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            now=self.clock()
            due=datetime.fromisoformat(db.execute('SELECT next_due FROM auto_timer WHERE id=1').fetchone()['next_due'])
            if now<due:return False
            if not self.enqueue():return False
            db.execute('UPDATE auto_timer SET next_due=? WHERE id=1',((now+timedelta(hours=1)).isoformat(),))
            return True


def safe_thumbnail(url):
    try:
        parsed=urlsplit(url or '')
        host=(parsed.hostname or '').lower()
        allowed=host in ('i.ytimg.com','i9.ytimg.com') or host.endswith('.cdninstagram.com') or host.endswith('.fbcdn.net')
        return url if parsed.scheme=='https' and allowed and not parsed.username and not parsed.password and parsed.port in (None,443) else None
    except (ValueError,TypeError):return None


def youtube_thumbnail(snippet):
    thumbnails=snippet.get('thumbnails',{})
    return next((url for size in ('maxres','standard','high','medium','default') if (url:=safe_thumbnail(thumbnails.get(size,{}).get('url')))),None)


def number(value):
    try:
        result=float(value)
        return result if math.isfinite(result) and result>=0 else None
    except (ValueError,TypeError):return None


class ChannelStore:
    def __init__(self,store):
        self.store=store
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS auto_channels (id TEXT PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS auto_videos (channel TEXT, video TEXT, body TEXT NOT NULL, PRIMARY KEY(channel,video));
                CREATE TABLE IF NOT EXISTS auto_history (channel TEXT, video TEXT, observed TEXT, body TEXT NOT NULL, PRIMARY KEY(channel,video,observed));''')

    def channels(self):
        with self.store.connect() as db:return [json.loads(r['body']) for r in db.execute('SELECT body FROM auto_channels ORDER BY id')]

    def channel(self,key):return next((c for c in self.channels() if c['key']==key),None)

    def save_channel(self,c):
        with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO auto_channels VALUES (?,?)',(c['key'],json.dumps(c)))

    def register(self,platform,account,dedicated=False):
        key=platform+':'+str(account['id'])
        c=self.channel(key) or {'key':key,'platform':platform,'account_id':str(account['id']),'enabled':True,'created_at':datetime.now(timezone.utc).isoformat()}
        c.update(name=account.get('username') or account.get('name') or account['id'])
        if dedicated:c['dedicated']=True
        self.save_channel(c);return c

    def videos(self,key):
        with self.store.connect() as db:return [json.loads(r['body']) for r in db.execute('SELECT body FROM auto_videos WHERE channel=? ORDER BY video',(key,))]

    def save_video(self,key,video,metrics,observed):
        old=next((v for v in self.videos(key) if v['id']==video['id']),{})
        old.update(video);old.setdefault('metrics',{}).update(metrics);old['updated_at']=observed
        encoded=json.dumps(old)
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO auto_videos VALUES (?,?,?)',(key,video['id'],encoded))
            db.execute('INSERT OR REPLACE INTO auto_history VALUES (?,?,?,?)',(key,video['id'],observed,encoded))

    def history(self,key,id):
        with self.store.connect() as db:return [json.loads(r['body']) for r in db.execute('SELECT body FROM auto_history WHERE channel=? AND video=? ORDER BY observed DESC LIMIT 100',(key,id))]


def install_automatic_analytics(app,store,vault,provider_factory):
    db=ChannelStore(store);pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='automatic-analytics')
    app.config['AUTO_ANALYTICS_POOL']=pool
    guard=threading.RLock();running=False;pending={};cancel=threading.Event()

    def checkpoint():
        if cancel.is_set():raise ProviderError('Collection cancelled. Previous observations are preserved.')

    def register_current():
        for platform in ('youtube','instagram'):
            account=vault.get(platform) or {}
            if account.get('id') and account.get('access_token'):db.register(platform,account)

    def selected(key):
        c=db.channel(key)
        if not c:abort(404)
        return c

    def profile(c):
        saved=vault.get('auto:'+c['key'])
        if saved:return saved
        current=vault.get(c['platform']) or {}
        if str(current.get('id',''))!=c['account_id'] or not current.get('access_token'):
            raise ProviderError('Authorize this analytics channel. A different publishing account is currently connected.')
        return dict(current,scopes=list(current.get('scopes') or []),fallback=True)

    def authorization(c,publisher):
        p=profile(c)
        if p.get('fallback'):
            token=publisher.token(c['platform'])
            return {'Authorization':'Bearer '+token},p
        if c['platform']=='youtube' and p.get('expires_at',0)<time.time()+90:
            config=p['config']
            result=decoded(publisher.session.post('https://oauth2.googleapis.com/token',data={
                'grant_type':'refresh_token','refresh_token':p['refresh_token'],
                'client_id':config['client_id'],'client_secret':config['client_secret']},timeout=(10,30)),'Analytics token refresh')
            p.update(access_token=result['access_token'],expires_at=time.time()+result.get('expires_in',3600))
            vault.set('auto:'+c['key'],p)
        return {'Authorization':'Bearer '+p['access_token']},p

    def existing_videos(c):
        videos={v['id']:{k:v[k] for k in ('id','title','url','published_at','thumbnail_url','media_product_type') if k in v} for v in db.videos(c['key'])}
        for clip in store.clips():
            receipt=clip.get('results',{}).get(c['platform'],{})
            id=receipt.get('video_id' if c['platform']=='youtube' else 'media_id')
            if id and str(receipt.get('account_id'))==c['account_id']:
                videos[id]=dict(videos.get(id,{}),id=id,title=clip['metadata']['youtube_title'],url=receipt.get('url',''),published_at=clip.get('submitted_at'))
        return videos

    def collect_channel(c):
        checkpoint()
        publisher=provider_factory(vault);headers,p=authorization(c,publisher)
        now=datetime.now(timezone.utc).isoformat();videos=existing_videos(c);notes=[]
        metrics={};observed_ids=set()
        if c['platform']=='youtube':
            try:
                channel=decoded(publisher.session.get(GOOGLE+'/youtube/v3/channels',params={'part':'contentDetails','id':c['account_id']},headers=headers,timeout=(10,25)),'YouTube video discovery').get('items',[])
                if channel:
                    playlist=channel[0]['contentDetails']['relatedPlaylists']['uploads']
                    items=decoded(publisher.session.get(GOOGLE+'/youtube/v3/playlistItems',params={'part':'snippet,contentDetails','playlistId':playlist,'maxResults':50},headers=headers,timeout=(10,25)),'YouTube recent uploads').get('items',[])
                    for item in items:
                        id=item['contentDetails']['videoId'];snippet=item.get('snippet',{})
                        videos[id]={'id':id,'title':snippet.get('title',id),'url':'https://www.youtube.com/watch?v='+id,'published_at':item['contentDetails'].get('videoPublishedAt',snippet.get('publishedAt')),'thumbnail_url':youtube_thumbnail(snippet) or videos.get(id,{}).get('thumbnail_url')}
            except Exception:notes.append('Recent-upload discovery failed; saved and CutVelo-posted videos are still checked.')
            ids=list(videos)
            for offset in range(0,len(ids),50):
                checkpoint()
                batch=ids[offset:offset+50]
                values=decoded(publisher.session.get(GOOGLE+'/youtube/v3/videos',params={'part':'statistics,status,snippet','id':','.join(batch)},headers=headers,timeout=(10,25)),'YouTube counts').get('items',[])
                for v in values:
                    s=v.get('statistics',{});id=v['id'];observed_ids.add(id)
                    videos[id]['thumbnail_url']=youtube_thumbnail(v.get('snippet',{})) or videos[id].get('thumbnail_url')
                    metrics[id]={'views':count(s.get('viewCount')),'likes':count(s.get('likeCount')),'comments':count(s.get('commentCount')),'visibility':v.get('status',{}).get('privacyStatus')}
            if YT_ANALYTICS_SCOPE in p.get('scopes',[]):
                end=datetime.now(timezone.utc).date()-timedelta(days=1);start=end-timedelta(days=27)
                for offset in range(0,len(ids),50):
                    checkpoint()
                    batch=ids[offset:offset+50]
                    try:
                        report=decoded(publisher.session.get('https://youtubeanalytics.googleapis.com/v2/reports',params={
                            'ids':'channel=='+c['account_id'],'startDate':str(start),'endDate':str(end),
                            'dimensions':'video','metrics':'views,engagedViews,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,shares',
                            'filters':'video=='+','.join(batch),'maxResults':200},headers=headers,timeout=(10,35)),'YouTube watch-time report')
                        columns=[h['name'] for h in report.get('columnHeaders',[])]
                        for values in report.get('rows',[]):
                            r=dict(zip(columns,values));id=str(r.get('video',''))
                            if id not in videos:continue
                            observed_ids.add(id);metrics.setdefault(id,{}).update(
                                average_watch_seconds=number(r.get('averageViewDuration')),
                                average_view_percentage=number(r.get('averageViewPercentage')),
                                report_views=count(r.get('views')),engaged_views=count(r.get('engagedViews')),
                                estimated_watch_minutes=number(r.get('estimatedMinutesWatched')),
                                report_start=str(start),report_end_requested=str(end),report_timezone='America/Los_Angeles',
                                watch_scope='Provider report for the requested 28 calendar days; recent days may be delayed. Not first-24-hour data.',watch_updated_at=now)
                    except Exception:notes.append('Watch-time report unavailable. Enable YouTube Analytics API and check Analytics permission; previous watch data is retained.')
            else:notes.append('Authorize YouTube Analytics to collect watch time and retention. Basic counts can still update.')
        else:
            config=p.get('config') or vault.get('instagram_config',{})
            base=META+'/'+config.get('version',META_VERSION)
            try:
                items=decoded(publisher.session.get(base+'/'+c['account_id']+'/media',params={'fields':'id,caption,permalink,timestamp,media_product_type,media_type,thumbnail_url,media_url,like_count,comments_count','limit':50},headers=headers,timeout=(10,30)),'Instagram recent media').get('data',[])
                for v in items:
                    id=v['id'];videos[id]={'id':id,'title':(v.get('caption') or id)[:150],'url':v.get('permalink',''),'published_at':v.get('timestamp'),'media_product_type':v.get('media_product_type'),'thumbnail_url':safe_thumbnail(v.get('thumbnail_url') or (v.get('media_url') if v.get('media_type')=='IMAGE' else None))}
                    metrics[id]={'likes':count(v.get('like_count')),'comments':count(v.get('comments_count'))};observed_ids.add(id)
            except Exception:notes.append('Recent-media discovery failed; saved and CutVelo-posted media are still checked.')
            insights_ok = False
            for id,video in videos.items():
                checkpoint()
                if id not in observed_ids:
                    try:
                        v=decoded(publisher.session.get(base+'/'+id,params={'fields':'id,like_count,comments_count,timestamp,media_product_type,thumbnail_url'},headers=headers,timeout=(10,25)),'Instagram counts')
                        metrics[id]={'likes':count(v.get('like_count')),'comments':count(v.get('comments_count'))};observed_ids.add(id)
                        video['media_product_type']=v.get('media_product_type')
                        video['thumbnail_url']=safe_thumbnail(v.get('thumbnail_url')) or video.get('thumbnail_url')
                    except Exception:continue
                names=['views','reach','saved','shares']
                if video.get('media_product_type')=='REELS':names.append('ig_reels_avg_watch_time')
                try:
                    report=decoded(publisher.session.get(base+'/'+id+'/insights',params={'metric':','.join(names)},headers=headers,timeout=(10,25)),'Instagram Insights')
                    values={r['name']:(r.get('values') or [{}])[0].get('value') for r in report.get('data',[])}
                    values.update({r['name']:r['total_value']['value'] for r in report.get('data',[]) if isinstance(r.get('total_value'),dict) and 'value' in r['total_value']})
                    metrics[id].update({k:count(values.get(k)) for k in ('views','reach','saved','shares')})
                    ms=number(values.get('ig_reels_avg_watch_time'))
                    metrics[id].update(average_watch_seconds=ms/1000 if ms is not None else None,average_watch_ms_raw=ms,
                                       watch_scope='Instagram lifetime media insight at this observation time; not an exact first-24-hour result.',watch_updated_at=now)
                    insights_ok = True
                except Exception:
                    try:
                        report=decoded(publisher.session.get(base+'/'+id+'/insights',params={'metric':'views'},headers=headers,timeout=(10,20)),'Instagram Insights')
                        values={r['name']:(r.get('values') or [{}])[0].get('value') for r in report.get('data',[])}
                        values.update({r['name']:r['total_value']['value'] for r in report.get('data',[]) if isinstance(r.get('total_value'),dict) and 'value' in r['total_value']})
                        if count(values.get('views')) is not None:
                            metrics[id]['views'] = count(values.get('views'))
                            insights_ok = True
                    except Exception:
                        pass
            if not insights_ok and 'instagram_manage_insights' not in p.get('scopes',[]):
                notes.append('Authorize Instagram Insights to collect views, reach and watch time. Basic likes/comments can still update.')
        for id in observed_ids:db.save_video(c['key'],videos[id],metrics.get(id,{}),now)
        try:
            app.config['POST_LAB'].sync(c,db.videos(c['key']))
        except Exception:
            notes.append('Post Lab update pending. Analytics are saved; the next collection will retry the lab link.')
        if videos and not observed_ids:notes.append('No video data was returned. Posts may be unavailable or the connection may need renewal.')
        latest=db.channel(c['key']) or c
        latest.update(last_attempt=now,last_success=now if observed_ids else latest.get('last_success'),notes=list(dict.fromkeys(notes)),error='',video_count=len(db.videos(c['key'])))
        db.save_channel(latest)

    def collect(keys=None):
        nonlocal running
        try:
            register_current()
            for c in db.channels():
                if cancel.is_set():break
                if not c.get('enabled') or (keys is not None and c['key'] not in keys):continue
                latest=db.channel(c['key']);latest.update(phase='Collecting',last_attempt=datetime.now(timezone.utc).isoformat());db.save_channel(latest)
                try:collect_channel(c)
                except Exception as exc:
                    latest=db.channel(c['key']) or c;latest.update(error=str(exc) if isinstance(exc,ProviderError) else 'Collection failed; previous data is preserved. Check the channel connection.');db.save_channel(latest)
                latest=db.channel(c['key']);latest['phase']='Idle';db.save_channel(latest)
        finally:
            with guard:running=False

    def enqueue(keys=None):
        nonlocal running
        with guard:
            if running:return False
            running=True
            cancel.clear()
        try:pool.submit(collect,keys)
        except Exception:
            with guard:running=False
            raise
        return True

    app.extensions['collect_automatic_analytics']=enqueue
    timer=AnalyticsTimer(store,enqueue)
    app.extensions['run_analytics_schedule']=timer.tick

    @app.get('/automatic-analytics')
    def automatic_page():return send_file(Path(__file__).parent/'static'/'automatic-analytics.html')

    @app.get('/api/automatic-analytics')
    def automatic_state():
        register_current()
        channels=db.channels()
        for c in channels:
            c['watch_authorized']=bool(vault.get('auto:'+c['key']))
            c['video_count']=len(db.videos(c['key']))
        return jsonify(channels=channels,running=running,next_collection_at=timer.next_due(),schedule='Every hour while CutVelo is running. Voyager does not need to be open. Overdue collection resumes when CutVelo reopens.',scope='Discovers the latest 50 uploads/media per channel and keeps previously saved history. Watch-time scopes are shown per video. Analytics channels do not change publishing accounts.')

    @app.get('/api/automatic-analytics/channels/<key>')
    def channel_detail(key):
        c=selected(key)
        videos=db.videos(key)
        history={}
        with store.connect() as connection:
            for row in connection.execute('SELECT video,body FROM auto_history WHERE channel=? ORDER BY observed',(key,)):
                history.setdefault(row['video'],[]).append(json.loads(row['body']))
        enriched=[]
        for v in videos:
            item=dict(v)
            h=history.get(v['id'],[])
            item['series']={
                'views':video_growth_series(v,h,'views'),
                'likes':video_growth_series(v,h,'likes'),
                'comments':video_growth_series(v,h,'comments'),
            }
            enriched.append(item)
        return jsonify(channel=c,videos=enriched)

    @app.get('/api/automatic-analytics/channels/<key>/videos/<id>/history')
    def video_history(key,id):
        selected(key);return jsonify(history=db.history(key,id))

    @app.get('/api/automatic-analytics/channels/<key>/chart')
    def automatic_chart(key):
        selected(key);history={}
        with store.connect() as connection:
            for row in connection.execute('SELECT video,body FROM auto_history WHERE channel=? ORDER BY observed',(key,)):
                history.setdefault(row['video'],[]).append(json.loads(row['body']))
        return jsonify(chart_series(db.videos(key),history,request.args))

    @app.post('/api/automatic-analytics/collect')
    def collect_route():
        body=request.get_json(silent=True) or {};key=body.get('channel')
        if key:selected(key)
        enqueue([key] if key else None);return jsonify(ok=True),202

    @app.post('/api/automatic-analytics/cancel')
    def cancel_collection():
        cancel.set();return jsonify(ok=True,running=running),202

    @app.post('/api/automatic-analytics/channels/<key>')
    def channel_settings(key):
        with guard:
            c=selected(key);c['enabled']=bool((request.get_json(silent=True) or {}).get('enabled'));db.save_channel(c)
        return jsonify(ok=True)

    # Separate, browser-bound read-only OAuth: does not replace/disarm publishing.
    @app.post('/api/automatic-analytics/connect/<platform>')
    def start_analytics_oauth(platform):
        if platform not in ('youtube','instagram'):abort(404)
        config=vault.get(platform+'_config') or {}
        if not config.get('client_id' if platform=='youtube' else 'app_id'):
            raise ValueError('Save the platform developer app configuration in Connections first.')
        body=request.get_json(silent=True) or {}
        is_mobile=bool(request.headers.get('X-Relay-Mobile-Token') or request.headers.get('Authorization'))
        raw_ret=str(body.get('return_url') or '').strip()
        return_url=raw_ret if re.match(r'^(?:exp|exps|relay|cutvelo)://',raw_ret,re.I) else ''
        state=secrets.token_urlsafe(32);binding=secrets.token_urlsafe(32);verifier=secrets.token_urlsafe(48)
        callback=request.host_url.rstrip('/')+'/auth/automatic-analytics/'+platform+'/callback'
        with guard:
            for key,value in list(pending.items()):
                if value['expires']<time.time():pending.pop(key)
            pending[state]={'platform':platform,'binding':binding,'verifier':verifier,'callback':callback,'config':config,'expires':time.time()+600,'mobile':is_mobile,'return_url':return_url}
        if platform=='youtube':
            import base64
            challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
            params={'client_id':config['client_id'],'redirect_uri':callback,'response_type':'code','scope':' '.join(YT_SCOPES),'access_type':'offline','prompt':'consent','state':state,'code_challenge':challenge,'code_challenge_method':'S256'}
            url='https://accounts.google.com/o/oauth2/v2/auth?'+urlencode(params)
        else:
            params={'client_id':config['app_id'],'redirect_uri':callback,'response_type':'code','scope':','.join(IG_SCOPES),'state':state}
            url='https://www.facebook.com/'+config.get('version',META_VERSION)+'/dialog/oauth?'+urlencode(params)
        response=jsonify(url=url,callback=callback);response.set_cookie('relay_aa_'+state[:12],binding,httponly=True,samesite='Lax',secure=request.is_secure,max_age=600,path='/auth/automatic-analytics/')
        return response

    @app.get('/auth/automatic-analytics/<platform>/callback')
    def analytics_callback(platform):
        state=request.args.get('state','')
        with guard:item=pending.pop(state,None)
        cookie_ok=item and (item.get('mobile') or secrets.compare_digest(item['binding'],request.cookies.get('relay_aa_'+state[:12],'')))
        if not item or item['platform']!=platform or item['expires']<time.time() or not cookie_ok:
            return 'Analytics sign-in expired or was opened in another browser. Return to Automatic Analytics and try again.',400
        if not request.args.get('code'):return 'Analytics permission was not granted. Your publishing connections are unchanged.',400
        config=item['config'];session=provider_factory(vault).session
        try:
            if platform=='youtube':
                tokens=decoded(session.post('https://oauth2.googleapis.com/token',data={'grant_type':'authorization_code','code':request.args['code'],'client_id':config['client_id'],'client_secret':config['client_secret'],'redirect_uri':item['callback'],'code_verifier':item['verifier']},timeout=(10,35)),'YouTube Analytics sign-in')
                scopes=tokens.get('scope','').split()
                if not set(YT_SCOPES)<=set(scopes) or not tokens.get('refresh_token'):raise ProviderError('Grant channel-read and YouTube Analytics permissions with offline access.')
                channels=decoded(session.get(GOOGLE+'/youtube/v3/channels',params={'part':'snippet','mine':'true'},headers={'Authorization':'Bearer '+tokens['access_token']},timeout=(10,30)),'Analytics channel lookup').get('items',[])
                if len(channels)!=1:raise ProviderError('Choose one YouTube channel during analytics sign-in.')
                account={'id':channels[0]['id'],'name':channels[0]['snippet']['title']}
                c=db.register(platform,account,True)
                vault.set('auto:'+c['key'],dict(account,access_token=tokens['access_token'],refresh_token=tokens['refresh_token'],expires_at=time.time()+tokens.get('expires_in',3600),scopes=scopes,config=config))
            else:
                base=META+'/'+config.get('version',META_VERSION)
                short=decoded(session.get(base+'/oauth/access_token',params={'client_id':config['app_id'],'client_secret':config['app_secret'],'redirect_uri':item['callback'],'code':request.args['code']},timeout=(10,35)),'Instagram Insights sign-in')
                long=decoded(session.get(base+'/oauth/access_token',params={'grant_type':'fb_exchange_token','client_id':config['app_id'],'client_secret':config['app_secret'],'fb_exchange_token':short['access_token']},timeout=(10,35)),'Instagram long-lived sign-in')
                user_headers={'Authorization':'Bearer '+long['access_token']}
                grants=decoded(session.get(base+'/me/permissions',headers=user_headers,timeout=(10,30)),'Instagram permissions').get('data',[])
                scopes=[r['permission'] for r in grants if r.get('status')=='granted']
                if 'instagram_manage_insights' not in scopes:raise ProviderError('Meta did not grant instagram_manage_insights. Add Insights permission in your Meta app and authorize again.')
                pages=decoded(session.get(base+'/me/accounts',params={'fields':'id,name,access_token,instagram_business_account{id,username}','limit':100},headers=user_headers,timeout=(10,30)),'Instagram authorized accounts').get('data',[])
                if not pages:
                    debug=decoded(session.get(base+'/debug_token',params={'input_token':long['access_token']},headers={'Authorization':'Bearer '+config['app_id']+'|'+config['app_secret']},timeout=(10,30)),'Authorized Pages').get('data',{})
                    if debug.get('is_valid') and str(debug.get('app_id'))==str(config['app_id']):
                        ids={str(id) for grant in debug.get('granular_scopes',[]) if grant.get('scope')=='pages_show_list' for id in grant.get('target_ids',[]) if str(id).isdigit()}
                        for id in sorted(ids)[:100]:pages.append(decoded(session.get(base+'/'+id,params={'fields':'id,name,access_token,instagram_business_account{id,username}'},headers=user_headers,timeout=(10,30)),'Authorized Page'))
                added=0
                for page in pages:
                    ig=page.get('instagram_business_account')
                    if not ig or not page.get('access_token'):continue
                    account={'id':ig['id'],'username':ig.get('username'),'name':ig.get('username') or page['name']}
                    c=db.register(platform,account,True);vault.set('auto:'+c['key'],dict(account,access_token=page['access_token'],scopes=scopes,config={'version':config.get('version',META_VERSION)}));added+=1
                if not added:raise ProviderError('No authorized professional Instagram accounts were returned.')
            ds = app.config.get('DRIVE_SYNC')
            if ds:
                ds.mark_state_dirty()
            enqueue()
        except (ProviderError,KeyError):
            return 'Analytics authorization could not finish. Check the required permissions and developer-app callback configuration, then return to Automatic Analytics. Publishing connections are unchanged.',400
        if item.get('mobile'):
            if item.get('return_url'):
                sep='&' if '?' in item['return_url'] else '?'
                response=redirect(item['return_url']+sep+'connected='+platform)
            else:
                html=("<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                      "<title>Analytics Connected — CutVelo</title></head>"
                      "<body style='font-family:-apple-system,system-ui,sans-serif;background:#0b1018;color:#fff;display:flex;align-items:center;"
                      "justify-content:center;min-height:100vh;margin:0;padding:24px;text-align:center'>"
                      "<div><h1>Analytics Connected</h1><p>You can close this window and return to CutVelo.</p></div></body></html>")
                response=app.make_response((html,200,{'Content-Type':'text/html; charset=utf-8'}))
        else:
            response=redirect('/automatic-analytics?connected='+platform)
        response.delete_cookie('relay_aa_'+state[:12],path='/auth/automatic-analytics/')
        return response
