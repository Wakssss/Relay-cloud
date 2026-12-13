"""Subtle crop-only punch-ins; preserve time, audio and the full-frame variant."""
import re


def zoom_block_reason(plan):
    if (plan or {}).get('layout')=='fit':return 'Campaign requires the full frame or prohibits cropping.'
    text='\n'.join((plan or {}).get('rules',[]))
    match=re.search(r"\b(?:no|without|do not|don't|never) (?:added )?(?:zoom|zooms|zooming|punch[- ]?ins?|cropping)\b|\b(?:keep|preserve) (?:the )?(?:entire|full|whole) frame\b|\blogo.{0,35}(?:fully visible|uncropped)\b",text,re.I)
    return 'Campaign framing rule: '+match.group(0) if match else ''


def zoom_allowed(plan):return not zoom_block_reason(plan)


def zoom_policy(source):
    plan=source.get('campaign') or {}
    blocked=zoom_block_reason(plan)
    if blocked:return {'allowed':False,'default_on':False,'reason':blocked}
    context=' '.join([source.get('filename',''),plan.get('title',''),plan.get('description','')])
    # Metadata is evidence about content type, not automatic visual understanding.
    match=re.search(r'\b(animated|animation|cartoon|anime|gameplay|montage|action sequence)\b',context,re.I)
    if match:
        return {'allowed':True,'default_on':False,'reason':'Zooms off by default: source/campaign metadata describes '+match.group(0)+'. Preserve the existing movement and framing; enable only for a specific emphasis.'}
    return {'allowed':True,'default_on':True,'reason':'Use sparse emphasis points only. A music beat alone does not justify a zoom.'}


def plan_zoom_cuts(cues,moment,plan=None,beats=None):
    if not zoom_allowed(plan):return []
    duration=moment['end']-moment['start'];events=[]
    anchors=[]
    for cue in cues:
        at=cue['start']-moment['start']
        if 1.8<=at<duration-1.5:
            emphasis=bool(re.search(r'\b(wait|why|what|actually|secret|never|finally|no way|wrong|surprise)\b',cue['text'],re.I))
            if emphasis:anchors.append((at,'Emphasis wording',emphasis))
    for at,reason,_ in sorted(anchors,key=lambda a:(not a[2],a[0])):
        if all(abs(at-e['start'])>=8 for e in events):
            events.append({'start':round(at,3),'end':round(min(at+2.2,duration-.3),3),'scale':1.1,'reason':reason})
        if len(events)>=min(2,max(1,int(duration/12))):break
    if beats is not None:
        snapped=[]
        for event in sorted(events,key=lambda e:e['start']):
            starts=[b for b in beats if 1<=b<duration-1.5 and abs(b-event['start'])<=.35 and (not snapped or b-snapped[-1]['end']>=2)]
            if not starts:continue
            start=min(starts,key=lambda b:abs(b-event['start']))
            ends=[b for b in beats if start+1<=b<=min(start+3,duration-.2)]
            if not ends:continue
            end=min(ends,key=lambda b:abs(b-start-2.2))
            snapped.append(dict(event,start=start,end=end,reason='Emphasis wording aligned to detected song beat',beat_synced=True))
        events=snapped
    return sorted(events,key=lambda e:e['start'])


def crop_graph(base,events,width=1080,height=1920):
    prefixed = base if str(base).lstrip().startswith('[0:v]') else '[0:v]' + base
    if not events:return prefixed
    # Fixed-size branches avoid resizing the output stream or shifting captions.
    # There is no subject tracking: the existing owner-chosen crop stays centred.
    enabled='+'.join(f"gte(t,{e['start']:.3f})*lt(t,{e['end']:.3f})" for e in events)
    return (prefixed+',split=2[zoom_base][zoom_in];'
            f'[zoom_in]scale={round(width*1.1/2)*2}:{round(height*1.1/2)*2},crop={width}:{height}:{round(width*.05)}:{round(height*.05)}[zoom_close];'
            f"[zoom_base][zoom_close]overlay=0:0:shortest=1:enable='{enabled}'")
