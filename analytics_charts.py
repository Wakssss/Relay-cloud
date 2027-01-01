"""Read-only charts from real cumulative observations; never infer daily counts."""
from datetime import datetime,timedelta,timezone
import math

SAST=timezone(timedelta(hours=2))


def timestamp(value):
    try:
        result=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result
    except (ValueError,TypeError):return None


def _clean_metric(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return value


def video_growth_series(video, history_rows, metric="views", now=None):
    """Build a single-video growth series anchored at 0 at publish time up to its latest observed count."""
    now = now or datetime.now(timezone.utc)
    if metric not in ("views", "likes", "comments"):
        raise ValueError("Choose a valid metric.")
    ordered = []
    seen_times = set()
    for obs in history_rows or []:
        at = timestamp(obs.get("updated_at"))
        if not at or at > now:
            continue
        val = _clean_metric((obs.get("metrics") or {}).get(metric))
        if val is None:
            continue
        iso = at.isoformat()
        if iso in seen_times:
            continue
        seen_times.add(iso)
        ordered.append((at, val))
    ordered.sort(key=lambda item: item[0])

    # Fallback to latest video snapshot if history has no numeric points for this metric yet.
    if not ordered:
        cur = _clean_metric((video.get("metrics") or {}).get(metric))
        if cur is not None:
            at = timestamp(video.get("updated_at")) or now
            ordered.append((at, cur))

    published = timestamp(video.get("published_at") or video.get("submitted_at"))
    points = []
    if ordered:
        first_at = ordered[0][0]
        if published and published < first_at:
            origin_at = published
            origin_label = "Published"
        else:
            origin_at = first_at - timedelta(hours=1)
            origin_label = "Start"
        # Always start from 0 so every individual video renders a true 0 -> current growth curve.
        points.append({
            "time": origin_at.isoformat(),
            "value": 0,
            "origin": True,
            "label": origin_label,
        })
        for at, val in ordered:
            points.append({
                "time": at.isoformat(),
                "value": val,
                "origin": False,
            })

    # Sample very long histories while always keeping the 0 origin and latest point.
    if len(points) > 250:
        origin_pt = points[0]
        last_pt = points[-1]
        middle = points[1:-1]
        stride = max(1, math.ceil(len(middle) / 248))
        points = [origin_pt, *middle[::stride], last_pt]

    current = ordered[-1][1] if ordered else None
    max_value = max((p["value"] for p in points), default=0)
    return {
        "metric": metric,
        "published_at": published.isoformat() if published else None,
        "current": current,
        "max_value": max_value,
        "observations": len(ordered),
        "points": points,
    }


def chart_series(videos,histories,args,now=None):
    now=now or datetime.now(timezone.utc)
    metric=args.get('metric','views');scope=args.get('scope','video');window=args.get('window','30')
    if metric not in ('views','likes','comments') or scope not in ('video','week','month','all') or window not in ('7','30','90','all'):
        raise ValueError('Choose a valid chart metric, collection and history range.')
    anchor=timestamp(args.get('anchor') or now.astimezone(SAST).date().isoformat())
    if not anchor:raise ValueError('Choose a valid collection date.')
    day=anchor.date();begin=end=None
    if scope=='week':
        begin=datetime.combine(day-timedelta(days=day.weekday()),datetime.min.time(),SAST);end=begin+timedelta(days=7)
    elif scope=='month':
        begin=datetime(day.year,day.month,1,tzinfo=SAST);end=(begin.replace(day=28)+timedelta(days=4)).replace(day=1)
    members=[]
    video_by_id={}
    for video in videos:
        id=video.get('id',video.get('video_id'))
        video_by_id[id]=video
        published=timestamp(video.get('published_at') or video.get('submitted_at'))
        if scope=='video' and id!=args.get('video'):continue
        if begin and (not published or not begin<=published<end):continue
        members.append(id)
    members=list(dict.fromkeys(members));events={}
    for id in members:
        for observation in histories.get(id,[]):
            at=timestamp(observation.get('updated_at'))
            if not at or at>now:continue
            value=_clean_metric(observation.get('metrics',{}).get(metric))
            events.setdefault(at,{})[id]=value
    cutoff=now-timedelta(days=int(window)) if window!='all' else None
    latest={};points=[]
    for at,values in sorted(events.items()):
        latest.update(values)
        if cutoff and at<cutoff:continue
        known=[latest.get(id) for id in members if latest.get(id) is not None]
        points.append({'time':at.isoformat(),'value':sum(known) if len(known)==len(members) and members else None,
                       'covered':len(known),'total':len(members)})
    # Optional 0-origin anchor for individual video charts so single-video growth always rises cleanly from 0.
    if scope=='video' and len(members)==1 and str(args.get('from_zero',''))=='1':
        valid_pts=[p for p in points if p['value'] is not None]
        if valid_pts:
            vid=video_by_id.get(members[0],{})
            first_at=timestamp(valid_pts[0]['time'])
            pub=timestamp(vid.get('published_at') or vid.get('submitted_at'))
            if pub and first_at and pub<first_at and (not cutoff or pub>=cutoff):
                origin_at=pub
            elif first_at:
                origin_at=first_at-timedelta(hours=1)
            else:
                origin_at=now-timedelta(hours=1)
            points.insert(0,{'time':origin_at.isoformat(),'value':0,'covered':1,'total':1,'origin':True})
    sampled=len(points)>2000 and all(p['value'] is not None for p in points)
    if sampled:
        stride=math.ceil(len(points)/1999);last=points[-1];points=points[::stride]
        if points[-1]!=last:points.append(last)
    return {'metric':metric,'scope':scope,'video_count':len(members),'points':points,'sampled':sampled,
            'cohort_start':begin.isoformat() if begin else None,'cohort_end':end.isoformat() if end else None,
            'measurement':'Cumulative counts observed by CutVelo. Weekly/monthly collections select videos by publication date in SAST; they are not views earned in that week/month. Videos with unknown publication dates are excluded from these collections. Totals carry each video’s last observed count forward. Gaps mean at least one video lacks a count. Coverage is limited to saved videos; this is not a full channel total.'}
