"""Local meme-effect library, tentative transcript cues and bounded audio mixes."""
import json
import math
from pathlib import Path
import re

ROOT=Path(__file__).resolve().parent.parent
LIBRARY=ROOT/'sound-effects'/'myinstants-meme'


def catalog():
    index=LIBRARY/'download-index.json'
    if not index.exists():return {}
    rows=json.loads(index.read_text(encoding='utf-8')).get('sounds',[])
    result={}
    for item in rows:
        if item.get('status')!='downloaded':continue
        path=(ROOT/item['file']).resolve()
        if not path.is_relative_to(LIBRARY.resolve()) or not path.is_file():continue
        result[item['slug']]={'id':item['slug'],'title':item['title'],'duration':item.get('duration',0),
            'path':str(path),'source_url':item['source_url'],'license':item.get('license','Unknown')}
    return result


def forbidden(plan):
    return bool(re.search(r'\b(?:no|without) (?:(?:added|outside|external) )?(?:sound effects|sfx|music|songs|trending sounds)\b|\b(?:do not|don.t) add (?:sound effects|sfx)\b',
        '\n'.join((plan or {}).get('rules',[])),re.I))


def validate_events(events,duration,bank,plan=None):
    if not isinstance(events,list) or len(events)>8:raise ValueError('Use at most eight effects per cut.')
    if events and forbidden(plan):raise ValueError('This campaign prohibits added sound effects.')
    result=[]
    for event in events:
        if not isinstance(event,dict) or event.get('sound_id') not in bank:raise ValueError('Choose a sound from the local library.')
        try:at=float(event['at']);length=float(event['length']);gain=float(event.get('gain_db',-12))
        except (KeyError,TypeError,ValueError):raise ValueError('Enter valid sound timing and volume.') from None
        sound=bank[event['sound_id']]
        if not all(math.isfinite(n) for n in (at,length,gain)) or not (0<=at<duration and .1<=length<=min(8,sound['duration'])+.001 and at+length<=duration+.001 and -36<=gain<=0):
            raise ValueError('Keep each effect inside the cut, under 8 seconds, and between -36 and 0 dB.')
        result.append({'sound_id':event['sound_id'],'at':at,'length':length,'gain_db':gain,'reason':str(event.get('reason','Owner placement'))[:250]})
    return sorted(result,key=lambda e:e['at'])


def suggest_events(cues,moment,bank,plan=None):
    if forbidden(plan):return []
    mapping=[(r'\b(what|huh|confused|why)\b','huh-cat-meme-88154','Question / confusion wording'),
             (r'\b(no way|surprise|shocked|unexpected|oh my god)\b','vine-boom-meme-7639','Surprise wording'),
             (r'\b(failed|wrong|seriously|bruh)\b','bruh-sound-effect-26614','Failure / disbelief wording')]
    events=[];duration=moment['end']-moment['start']
    for i,cue in enumerate(cues):
        at=cue['end']-moment['start']+.08
        if at<1 or at>duration-.6:continue
        if events and at-events[-1]['at']<7:continue
        for pattern,sound_id,reason in mapping:
            if sound_id in bank and re.search(pattern,cue['text'],re.I):
                length=min(bank[sound_id]['duration'],1.4,duration-at-.15)
                if length>=.1:events.append({'sound_id':sound_id,'at':round(at,3),'length':round(length,3),'gain_db':-12,'reason':reason+'; tentative transcript cue, review context'})
                break
        if len(events)>=min(4,max(1,int(duration/10))):break
    return events


def audio_graph(events,duration,has_audio,music=None):
    """Normalise effects, duck only the effects under speech, preserve original speech."""
    filters=[];labels=[]
    if has_audio:filters.append('[0:a]aresample=48000,asetpts=PTS-STARTPTS[voice]')
    else:filters.append(f'anullsrc=r=48000:cl=stereo,atrim=duration={duration}[voice]')
    for i,event in enumerate(events,1):
        n=event['length'];fade=min(.08,n/3);delay=round(event['at']*1000)
        filters.append(f'[{i}:a]atrim=duration={n},asetpts=PTS-STARTPTS,aresample=48000,loudnorm=I=-20:TP=-4:LRA=7,volume={event["gain_db"]}dB,afade=t=out:st={max(0,n-fade)}:d={fade},adelay={delay}:all=1[sfx{i}]')
        labels.append(f'[sfx{i}]')
    if music:
        i=len(events)+1
        filters.append(f'[{i}:a]atrim=start={music["offset"]}:duration={duration},asetpts=PTS-STARTPTS,aresample=48000,volume={music["gain_db"]}dB,afade=t=out:st={max(0,duration-.15)}:d=0.15[music]')
        labels.append('[music]')
    filters.append(''.join(labels)+f'amix=inputs={len(labels)}:normalize=0:duration=longest[effects]')
    filters.append('[voice]asplit=2[original][detector]')
    filters.append('[effects][detector]sidechaincompress=threshold=0.03:ratio=8:attack=5:release=120[ducked]')
    filters.append(f'[original][ducked]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.89:level=false,atrim=duration={duration}[audioout]')
    return ';'.join(filters)
