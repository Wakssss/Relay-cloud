"""Experimental watch-time regression. No external AI or invented training data."""
import hashlib
import json
import math
import re

FEATURES = ['duration', 'question', 'curiosity', 'reaction', 'story_turn', 'speech_density', 'sentence_end']
MIN_MOMENTS = 30
MIN_SOURCES = 5


def features(moment, cues):
    selected = [c for c in cues if c['end'] > moment['start'] and c['start'] < moment['end']]
    text = ' '.join(c['text'] for c in selected)
    opening = selected[0]['text'] if selected else moment.get('hook', '')
    duration = moment['end'] - moment['start']
    signal = lambda pattern, value: float(bool(re.search(pattern, value, re.I)))
    return [duration/180, float('?' in opening),
            signal(r'\b(what|why|how|wait|imagine|never|look)\b',opening),
            signal(r'\b(funny|laugh|surprise|crazy|unexpected|unbelievable|no way)\b',text),
            signal(r'\b(but|then|finally|until|suddenly|turns out)\b',text),
            min(5,len(text.split())/duration)/5,
            signal(r'[.!?]$',text)]


def predict(model, vector):
    return max(0, sum(a*b for a,b in zip(model['coefficients'],[1,*vector])))


def fit(rows):
    """Small ridge regression with a free intercept; seven bounded features."""
    n = len(FEATURES)+1
    a = [[0.0]*n for _ in range(n)]
    b = [0.0]*n
    for row in rows:
        x=[1,*row['features']]
        for i in range(n):
            b[i]+=x[i]*row['watch_ratio']
            for j in range(n):a[i][j]+=x[i]*x[j]
    for i in range(1,n):a[i][i]+=1.0
    matrix=[a[i]+[b[i]] for i in range(n)]
    for i in range(n):
        pivot=max(range(i,n),key=lambda j:abs(matrix[j][i]))
        matrix[i],matrix[pivot]=matrix[pivot],matrix[i]
        divisor=matrix[i][i]
        if abs(divisor)<1e-10:raise ValueError('Training data has insufficient variation.')
        matrix[i]=[v/divisor for v in matrix[i]]
        for j in range(n):
            if j==i:continue
            factor=matrix[j][i]
            matrix[j]=[v-factor*w for v,w in zip(matrix[j],matrix[i])]
    return {'coefficients':[matrix[i][-1] for i in range(n)],'features':FEATURES}


def train(rows):
    moments={r['moment_key'] for r in rows};sources={r['source_id'] for r in rows}
    if len(moments)<MIN_MOMENTS or len(sources)<MIN_SOURCES:
        raise ValueError(f'Collect at least {MIN_MOMENTS} distinct moments from {MIN_SOURCES} source videos for this platform and observation window. This is a starting threshold, not a guarantee of accuracy.')
    # Whole sources stay together, so variants of the same footage cannot leak across the split.
    ordered=sorted(sources,key=lambda s:hashlib.sha256(s.encode()).hexdigest())
    held=set(ordered[:max(1,len(ordered)//5)])
    training=[r for r in rows if r['source_id'] not in held]
    testing=[r for r in rows if r['source_id'] in held]
    baseline=sum(r['watch_ratio'] for r in training)/len(training)
    candidate=fit(training)
    mae=sum(abs(predict(candidate,r['features'])-r['watch_ratio']) for r in testing)/len(testing)
    baseline_mae=sum(abs(baseline-r['watch_ratio']) for r in testing)/len(testing)
    model=fit(rows)
    model.update(active=mae<baseline_mae, rows=len(rows), moments=len(moments), sources=len(sources),
                 heldout_rows=len(testing), model_mae=mae, baseline_mae=baseline_mae,
                 heldout_sources=sorted(held), training_sources=sorted(sources-held),
                 target='average watch seconds / clip duration', experimental=True)
    return model


class Engagement:
    def __init__(self,store):
        self.store=store
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS engagement_results (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS engagement_models (id TEXT PRIMARY KEY, body TEXT NOT NULL)')

    def rows(self,platform,window):
        with self.store.connect() as db:
            rows=[json.loads(r['body']) for r in db.execute('SELECT body FROM engagement_results')]
        return [r for r in rows if r['platform']==platform and r['window_hours']==window]

    def model(self,platform,window):
        with self.store.connect() as db:
            row=db.execute('SELECT body FROM engagement_models WHERE id=?',(f'{platform}:{window}',)).fetchone()
        return json.loads(row['body']) if row else None

    def record(self,source,export,variant,body):
        platform=body.get('platform');window=body.get('window_hours',24)
        if platform not in ('youtube','instagram') or window not in (24,72,168):
            raise ValueError('Choose YouTube or Instagram and a 24-hour, 72-hour or 7-day observation window.')
        try:
            views=int(body['views']);watch=float(body['average_watch_seconds'])
        except (KeyError,ValueError,TypeError,OverflowError):
            raise ValueError('Enter views and average watch duration in seconds.') from None
        duration=export['moment']['end']-export['moment']['start']
        if views<1 or not math.isfinite(watch) or not 0<=watch<=duration*10:
            raise ValueError('Enter positive views and a valid average watch duration. Rewatches may exceed clip duration.')
        moment_key=source['id']+':'+export['moment']['id']
        # Re-renders of a moment overwrite its observation rather than inflating the dataset.
        key=f'{moment_key}:{variant}:{platform}:{window}'
        row={'id':key,'source_id':source['id'],'moment_key':moment_key,'export_id':export['id'],
             'variant':variant,'platform':platform,'window_hours':window,'views':views,
             'average_watch_seconds':watch,'watch_ratio':watch/duration,
             'features':export.get('engagement_features') or features(export['moment'],source.get('cues',[]))}
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO engagement_results VALUES (?,?)',(key,json.dumps(row)))
            # Changed data requires an explicit retrain; never keep stale predictions active.
            db.execute('DELETE FROM engagement_models WHERE id=?',(f'{platform}:{window}',))

    def train(self,platform,window):
        model=train(self.rows(platform,window))
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO engagement_models VALUES (?,?)',(f'{platform}:{window}',json.dumps(model)))
        return model

    def status(self,platform,window):
        rows=self.rows(platform,window)
        model=self.model(platform,window)
        return {'rows':len(rows),'moments':len({r['moment_key'] for r in rows}),
                'sources':len({r['source_id'] for r in rows}),'required_moments':MIN_MOMENTS,
                'required_sources':MIN_SOURCES,'model':{k:v for k,v in model.items() if k!='coefficients'} if model else None}
