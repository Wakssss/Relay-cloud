"""Local onset/tempo estimation. Detected beats are reviewable, never guaranteed."""
import math
import re
from pathlib import Path
import numpy as np


def detect_beats(samples, rate=11025):
    samples=np.asarray(samples,dtype=float)
    hop=256;size=1024
    if len(samples)<rate*3:return {'beats':[], 'bpm':None,'confidence':0}
    frames=np.lib.stride_tricks.sliding_window_view(samples,size)[::hop]
    chunks=[];previous=None
    for start in range(0,len(frames),2048):
        spectrum=np.log1p(np.abs(np.fft.rfft(frames[start:start+2048]*np.hanning(size),axis=1)))
        if previous is not None:spectrum=np.vstack([previous,spectrum])
        chunks.append(np.maximum(np.diff(spectrum,axis=0),0).sum(axis=1))
        previous=spectrum[-1:]
    flux=np.concatenate(chunks)
    flux=np.maximum(flux-np.median(flux),0)
    energy=float(np.dot(flux,flux))
    if energy<1e-8:return {'beats':[],'bpm':None,'confidence':0}
    # FFT autocorrelation keeps long songs bounded in time and memory.
    n=1<<(2*len(flux)-1).bit_length()
    power=np.fft.rfft(flux,n);corr=np.fft.irfft(power*power.conjugate(),n)[:len(flux)]
    lo=round(rate/hop*60/180);hi=min(round(rate/hop*60/65),len(flux)-1)
    lag=max(range(lo,hi+1),key=lambda k:corr[k])
    confidence=float(corr[lag]/energy)
    peaks=np.where((flux[1:-1]>flux[:-2])&(flux[1:-1]>=flux[2:])&(flux[1:-1]>np.percentile(flux,65)))[0]+1
    if confidence<.12 or len(peaks)<4:return {'beats':[],'bpm':None,'confidence':round(confidence,3)}
    # Select phase by onset energy; snap each grid position only to a nearby observed onset.
    intervals=np.diff(peaks)
    plausible=intervals[(intervals>lag*.75)&(intervals<lag*1.25)]
    period=float(plausible.mean()) if len(plausible)>=4 else float(lag)
    phase=max(np.arange(0,period,.5),key=lambda k:float(np.interp(np.arange(k,len(flux),period),np.arange(len(flux)),flux).sum()))
    beats=[]
    for target in np.arange(phase,len(flux),period):
        if not len(peaks):break
        peak=int(peaks[np.argmin(abs(peaks-target))])
        if abs(peak-target)*hop/rate<=.10:
            at=(peak*hop+size/2+hop)/rate
            if not beats or at-beats[-1]>.20:beats.append(round(at,4))
    if len(beats)<4:beats=[]
    return {'beats':beats,'bpm':round(60*rate/hop/period,1) if beats else None,'confidence':round(confidence,3)}


def music_block_reason(plan):
    text='\n'.join([str((plan or {}).get('description','')),*[str(r) for r in (plan or {}).get('rules',[])]])
    match=re.search(
        r"\b(?:no|without|do not|don't|never|avoid|must not|prohibit(?:ed)?)\s+"
        r"(?:add(?:ed|ing)?\s+|us(?:e|ing)\s+|includ(?:e|ing)\s+|contain(?:ing)?\s+|put(?:ting)?\s+)?"
        r"(?:(?:any|extra|added|background|outside|external|third[- ]party|copyright(?:ed)?|trending)\s+)*"
        r"(?:music|songs?|soundtracks?|beats?|background\s+audio|trending\s+sounds?)\b"
        r"|\b(?:original|raw|creator'?s?)\s+(?:audio|sound)\s+only\b"
        r"|\b(?:keep|preserve)\s+(?:the\s+)?original\s+(?:audio|sound)\s+(?:only|untouched|unaltered)\b"
        r"|\b(?:do not|don't|never)\s+(?:alter|change|replace|modify)\s+(?:the\s+)?(?:original\s+)?audio\b",
        text,
        re.I,
    )
    return 'Campaign audio rule: '+match.group(0) if match else ''


def settings(track,body):
    try:offset=float(body.get('offset',track.get('offset',0)));gain=float(body.get('gain_db',track.get('gain_db',-18)))
    except (ValueError,TypeError):raise ValueError('Choose a valid song offset and volume.') from None
    if not math.isfinite(offset) or not 0<=offset<track['duration']:raise ValueError('Song offset must be inside the uploaded track.')
    if not math.isfinite(gain) or not -36<=gain<=0:raise ValueError('Song volume must be between -36 and 0 dB.')
    return dict(track,offset=offset,gain_db=gain)


def track_path(source,track,base_dir=None):
    token=track.get('id','')
    if not re.fullmatch('[0-9a-f]{32}',token):raise ValueError('Invalid saved soundtrack.')
    if base_dir is not None:
        cand = Path(base_dir)/('music-'+token)/'track.audio'
        if cand.is_file():
            return cand
    return Path(source['video']).parent/('music-'+token)/'track.audio'


def relative_beats(track,duration):
    return [round(t-track['offset'],4) for t in track.get('beats',[]) if track['offset']<=t<track['offset']+duration]
