"""Automatic post-to-outcome links, channel-specific comparisons and model training."""
from datetime import datetime, timezone, timedelta
import hashlib
import json
import math
import statistics

from flask import abort, jsonify, request
from engagement import train, MIN_MOMENTS, MIN_SOURCES

MIN_PLAYS = 1000
MIN_LAB_VIEWS = 1000
REVIEW_MIN_DAYS = 7
REVIEW_MAX_DAYS = 9
MIN_COMPARISONS = 5


def utc_now():return datetime.now(timezone.utc)


def parsed(value):
    try:
        date=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return date.astimezone(timezone.utc) if date.utcoffset() is not None else None
    except (ValueError,TypeError):return None


def finite(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>=0


class PostLab:
    def __init__(self,store,clock=utc_now):
        self.store=store;self.clock=clock
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS post_lab_meta (id TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS post_lab_posts (id TEXT PRIMARY KEY, channel TEXT, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS post_lab_models (channel TEXT PRIMARY KEY, body TEXT NOT NULL);''')
            db.execute('INSERT OR IGNORE INTO post_lab_meta VALUES (?,?)',('cutover',clock().isoformat()))
            self.cutover=db.execute('SELECT value FROM post_lab_meta WHERE id=?',('cutover',)).fetchone()['value']

    def posts(self,channel=None):
        with self.store.connect() as db:
            query='SELECT body FROM post_lab_posts'+(' WHERE channel=?' if channel else '')
            rows=db.execute(query,(channel,) if channel else ()).fetchall()
        return [json.loads(r['body']) for r in rows]

    def save(self,post):
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO post_lab_posts VALUES (?,?,?)',(post['id'],post['channel'],json.dumps(post)))

    def clear(self,channel=None):
        """Clear tracked Engagement Lab posts (and advance cutover when clearing all so old clips do not re-enroll)."""
        with self.store.connect() as db:
            if channel:
                removed=db.execute('DELETE FROM post_lab_posts WHERE channel=?',(channel,)).rowcount
                db.execute('DELETE FROM post_lab_models WHERE channel=?',(channel,))
            else:
                removed=db.execute('DELETE FROM post_lab_posts').rowcount
                db.execute('DELETE FROM post_lab_models')
                now_iso=self.clock().isoformat()
                db.execute('INSERT OR REPLACE INTO post_lab_meta VALUES (?,?)',('cutover',now_iso))
                self.cutover=now_iso
        return removed

    @staticmethod
    def _observed_views(metrics):
        if not isinstance(metrics,dict):return 0
        vals=[metrics.get(k) for k in ('views','engaged_views','report_views') if finite(metrics.get(k))]
        return max(vals) if vals else 0

    def enroll(self,clip):
        submitted=parsed(clip.get('submitted_at'))
        if clip.get('backend')!='direct' or not submitted or submitted<parsed(self.cutover):return
        provenance=clip.get('studio_provenance') or {}
        duration=clip.get('info',{}).get('duration')
        vector=provenance.get('features')
        valid_features=isinstance(vector,list) and len(vector)==7 and all(finite(v) for v in vector)
        for platform,r in clip.get('results',{}).items():
            video_id=r.get('video_id' if platform=='youtube' else 'media_id')
            account=r.get('account_id')
            if platform not in ('youtube','instagram') or not video_id or not account:continue
            channel=platform+':'+str(account);id=channel+':'+str(video_id)
            with self.store.connect() as db:
                if db.execute('SELECT 1 FROM post_lab_posts WHERE id=?',(id,)).fetchone():continue
                post={'id':id,'channel':channel,'platform':platform,'account_id':str(account),'video_id':str(video_id),
                      'clip_id':clip['id'],'title':clip.get('metadata',{}).get('youtube_title',clip.get('filename','Video')),
                      'url':r.get('url',''),'submitted_at':submitted.isoformat(),'enrolled_at':self.clock().isoformat(),
                      'duration':duration,'metadata':clip.get('metadata',{}),'source_id':provenance.get('source_id') or 'file:'+clip.get('hash',clip['id']),
                      'moment_key':provenance.get('moment_id') or clip.get('hash',clip['id']),
                      'features':vector if valid_features else None,'feature_kind':'transcript' if valid_features else 'metadata_only',
                      'post_state':r.get('state'),'status':'watching_for_1k','qualified_1k':False,'qualified_at':None,
                      'latest_metrics':{},'review':None}
                db.execute('INSERT OR IGNORE INTO post_lab_posts VALUES (?,?,?)',(id,channel,json.dumps(post)))

    def reconcile(self):
        for clip in self.store.clips():self.enroll(clip)

    def sync(self,channel,videos):
        self.reconcile()
        lookup={v['id']:v for v in videos}
        existing_ids={p['video_id'] for p in self.posts(channel['key'])}
        now=self.clock()
        cutover_dt=parsed(self.cutover)
        # Auto-enroll any posted channel video after cutover that crosses 1,000+ views so no 1K+ winner is ever missed.
        for video in videos:
            vid=str(video.get('id') or '')
            if not vid or vid in existing_ids:continue
            pub=parsed(video.get('published_at'))
            if not pub or (cutover_dt and pub<cutover_dt):continue
            metrics=video.get('metrics') or {}
            if self._observed_views(metrics)<MIN_LAB_VIEWS:continue
            parts=channel['key'].split(':',1)
            platform=parts[0] if len(parts)==2 else channel.get('platform','youtube')
            account=parts[1] if len(parts)==2 else str(channel.get('account_id',''))
            pid=channel['key']+':'+vid
            post={'id':pid,'channel':channel['key'],'platform':platform,'account_id':account,'video_id':vid,
                  'clip_id':None,'title':video.get('title') or vid,'url':video.get('url',''),
                  'submitted_at':pub.isoformat(),'enrolled_at':now.isoformat(),'duration':None,'metadata':{},
                  'source_id':'channel:'+vid,'moment_key':vid,'features':None,'feature_kind':'metadata_only',
                  'post_state':'published','status':'collecting_first_week','qualified_1k':True,'qualified_at':now.isoformat(),
                  'latest_metrics':metrics,'review':None}
            self.save(post)
            existing_ids.add(vid)
        for post in self.posts(channel['key']):
            video=lookup.get(post['video_id'])
            if not video:continue
            metrics=video.get('metrics',{})
            published=parsed(video.get('published_at')) or parsed(post['submitted_at'])
            age=max(0,(now-published).total_seconds()/86400)
            post.update(latest_metrics=metrics,analytics_updated_at=video.get('updated_at'),published_at=published.isoformat(),age_days=round(age,2))
            if video.get('url'):post['url']=video['url']
            visibility=metrics.get('visibility') if post['platform']=='youtube' else 'public'
            post['visibility']=visibility
            obs_views=self._observed_views(metrics)
            if obs_views>=MIN_LAB_VIEWS and not post.get('qualified_1k'):
                post['qualified_1k']=True
                post['qualified_at']=now.isoformat()
            if post['review']:
                # Frozen comparable outcomes are not overwritten by rolling/lifetime totals.
                post['status']='review_captured'
                post['qualified_1k']=True
            elif visibility!='public':post['status']='awaiting_publication'
            elif not post.get('qualified_1k') and age<REVIEW_MIN_DAYS:post['status']='watching_for_1k'
            elif age<REVIEW_MIN_DAYS:post['status']='collecting_first_week'
            elif age>REVIEW_MAX_DAYS:post['status']='missed_comparable_window'
            else:
                watch=metrics.get('average_watch_seconds');duration=post.get('duration')
                watch_at=parsed(metrics.get('watch_updated_at'));counts_at=parsed(video.get('updated_at'))
                sample=metrics.get('engaged_views')
                if sample is None:sample=metrics.get('report_views') if post['platform']=='youtube' else metrics.get('views')
                recent=lambda value:value is not None and 0<=(now-value).total_seconds()<=48*3600
                review_start=published+timedelta(days=REVIEW_MIN_DAYS)
                if not finite(watch) or not recent(watch_at) or not recent(counts_at) or watch_at<review_start or counts_at<review_start:post['status']='waiting_for_watch_report'
                elif not finite(sample) or sample<MIN_PLAYS:post['status']='too_few_observed_plays'
                elif not finite(duration) or duration<=0:post['status']='missing_clip_duration'
                elif watch/duration>10:post['status']='check_watch_measurement'
                else:
                    post['review']={'captured_at':now.isoformat(),'age_days':round(age,3),'watch_ratio':watch/duration,
                                    'average_watch_seconds':watch,'duration':duration,'observed_plays':sample,
                                    'views':metrics.get('views'),'likes':metrics.get('likes'),'comments':metrics.get('comments'),
                                    'watch_observed_at':metrics.get('watch_updated_at'),'counts_observed_at':video.get('updated_at'),
                                    'report_start':metrics.get('report_start'),'report_end_requested':metrics.get('report_end_requested'),
                                    'measurement':metrics.get('watch_scope','Unknown provider scope'),
                                    'protocol':'first available observation between day 7 and day 9; not an exact first-7-day report'}
                    post['status']='review_captured'
                    post['qualified_1k']=True
                    post.setdefault('qualified_at',now.isoformat())
            self.save(post)
        self.retrain(channel['key'])

    def model(self,channel):
        with self.store.connect() as db:row=db.execute('SELECT body FROM post_lab_models WHERE channel=?',(channel,)).fetchone()
        return json.loads(row['body']) if row else None

    def retrain(self,channel):
        # Variants of one moment count once and remain in the same source group.
        selected={}
        for p in sorted(self.posts(channel),key=lambda p:(p.get('enrolled_at',''),p['id'])):
            if p.get('review') and p.get('feature_kind')=='transcript':
                selected.setdefault((p['source_id'],p['moment_key']),p)
        rows=[{'source_id':p['source_id'],'moment_key':p['source_id']+':'+p['moment_key'],
               'features':p['features'],'watch_ratio':p['review']['watch_ratio']} for p in selected.values()]
        rows.sort(key=lambda r:(r['source_id'],r['moment_key']))
        if len(rows)<MIN_MOMENTS or len({r['source_id'] for r in rows})<MIN_SOURCES:return
        signature=hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()
        old=self.model(channel)
        if old and old.get('signature')==signature:return
        model=train(rows)
        model.update(channel=channel,signature=signature,trained_at=self.clock().isoformat(),protocol='day_7_to_9_observation',
                     target='observed watch ratio from first qualifying day-7-to-9 snapshot; provider latency applies')
        with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO post_lab_models VALUES (?,?)',(channel,json.dumps(model)))

    def report(self,channel):
        all_posts=self.posts(channel)
        # Only posts that have crossed 1,000+ views (or already captured a qualifying review) appear in the Engagement Lab.
        posts=[p for p in all_posts if p.get('qualified_1k') or p.get('review') or self._observed_views(p.get('latest_metrics'))>=MIN_LAB_VIEWS]
        watching_count=max(0,len(all_posts)-len(posts))
        reviewed=[p for p in posts if p.get('review')]
        unique={}
        for p in sorted(reviewed,key=lambda p:p.get('enrolled_at','')):
            if finite(p['review'].get('watch_ratio')):unique.setdefault((p['source_id'],p['moment_key']),p)
        eligible=list(unique.values())
        median=statistics.median([p['review']['watch_ratio'] for p in eligible]) if eligible else None
        ordered=sorted(eligible,key=lambda p:p['review']['watch_ratio'])
        for post in posts:
            post['findings']=[];review=post.get('review');post['comparison']='Not enough comparable channel posts'
            if not review:
                post['findings'].append('Crossed 1,000+ views — collecting watch-time observations before scoring.')
                if post['feature_kind']=='metadata_only':post['findings'].append('No source transcript linked. Content-level hook analysis and model training are unavailable for this upload.')
                continue
            if len(eligible)>=MIN_COMPARISONS:
                ratio=review['watch_ratio'];band=max(1,len(eligible)//3)
                if ratio>median and ratio>=ordered[-band]['review']['watch_ratio']:post['comparison']='Stronger watch-time performer'
                elif ratio<median and ratio<=ordered[band-1]['review']['watch_ratio']:post['comparison']='Weaker watch-time performer'
                else:post['comparison']='Near the channel middle'
                post['findings'].append(f"Observed watch ratio {ratio:.0%}; this channel's comparable median is {median:.0%} ({len(eligible)} posts).")
                if ratio<median:post['findings'].append('Review the opening, context and pacing against stronger clips. Average watch time does not identify the drop-off point or prove the cause.')
                else:post['findings'].append('Use this as a review example; it does not prove which creative choice caused the result.')
            post['findings'].append(f"Comparison captured at age {review['age_days']:.1f} days with {review['observed_plays']} observed plays. Provider measurement scope and audience exposure still differ.")
            if post['feature_kind']=='metadata_only':post['findings'].append('Metadata-only upload: tracked and compared, excluded from transcript-feature model training.')
        trained=self.model(channel)
        model={k:v for k,v in trained.items() if k!='coefficients'} if trained else None
        patterns=[]
        if len(eligible)>=MIN_COMPARISONS:
            n=max(1,len(eligible)//3);strong=ordered[-n:];weak=ordered[:n]
            patterns.append(f"Stronger-watch group median clip length: {statistics.median(p['duration'] for p in strong):.1f}s; weaker-watch group: {statistics.median(p['duration'] for p in weak):.1f}s. This is an association, not an optimal-length rule.")
        transcript=[p for p in ordered if p['feature_kind']=='transcript']
        if len(transcript)>=10:
            n=max(3,len(transcript)//3);strong=transcript[-n:];weak=transcript[:n]
            questions=lambda group:sum(p['features'][1]>0 for p in group)
            patterns.append(f"Question openings: {questions(strong)}/{len(strong)} stronger-watch clips versus {questions(weak)}/{len(weak)} weaker-watch clips with transcripts. Review the examples before changing your editing rules.")
        return {'posts':posts,'watching_count':watching_count,'total_tracked':len(all_posts),'min_views':MIN_LAB_VIEWS,
                'reviewed':len(reviewed),'comparable_moments':len(eligible),'training_moments':len({(p['source_id'],p['moment_key']) for p in reviewed if p['feature_kind']=='transcript'}),
                'training_sources':len({p['source_id'] for p in reviewed if p['feature_kind']=='transcript'}),
                'median_watch_ratio':median,'model':model,'minimum_comparisons':MIN_COMPARISONS,
                'required_moments':MIN_MOMENTS,'required_sources':MIN_SOURCES,'minimum_plays':MIN_PLAYS,'cutover':self.cutover,'patterns':patterns}


def install_post_lab(app,lab):
    @app.get('/api/post-lab')
    def lab_overview():
        lab.reconcile()
        channels={}
        with lab.store.connect() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='auto_channels'").fetchone():
                for r in db.execute('SELECT body FROM auto_channels'):
                    c=json.loads(r['body']);channels[c['key']]={'key':c['key'],'name':c['name'],'platform':c['platform']}
        for post in lab.posts():channels.setdefault(post['channel'],{'key':post['channel'],'name':post['account_id'],'platform':post['platform']})
        return jsonify(channels=list(channels.values()),cutover=lab.cutover,min_views=MIN_LAB_VIEWS)

    @app.get('/api/post-lab/channels/<key>')
    def lab_channel(key):
        if not key.startswith(('youtube:','instagram:')):abort(404)
        lab.reconcile();return jsonify(lab.report(key))

    @app.post('/api/post-lab/clear')
    def lab_clear():
        body=request.get_json(silent=True) or {}
        channel=body.get('channel') or None
        if channel and not str(channel).startswith(('youtube:','instagram:')):abort(400)
        removed=lab.clear(channel=channel)
        return jsonify(ok=True,removed=removed,cutover=lab.cutover)
