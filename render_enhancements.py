"""Optional SDR finishing and motion interpolation, before caption compositing."""
import re


def settings(body,plan=None):
    text='\n'.join((plan or {}).get('rules',[]))
    blocked=bool(re.search(r'original footage only|no (?:visual alterations|color grading|colour grading)|character alterations|do not change the characters',text,re.I))
    try:
        fps=30 if int(body.get('fps') or 60)<60 else 60
    except (TypeError,ValueError):
        fps=60
    return {'fps':fps,'optical_flow':body.get('optical_flow') is True and not blocked,
            'smart_hdr':body.get('smart_hdr') is True and not blocked,
            'campaign_skipped':body.get('campaign_skipped') is True or blocked and (body.get('optical_flow') is True or body.get('smart_hdr') is True)}


def filters(options):
    result=[]
    try:
        fps=30 if int((options or {}).get('fps') or 60)<60 else 60
    except (TypeError,ValueError):
        fps=60
    if options.get('smart_hdr'):
        # Modest temporally smoothed adaptive levels. Output remains ordinary SDR.
        result+=['normalize=smoothing=60:independence=0:strength=0.12',"curves=all='0/0 0.25/0.24 0.75/0.77 1/1'"]
    if options.get('optical_flow'):
        result+=[f'minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1:scd=fdiff:scd_threshold=10']
    else:result+=[f'fps={fps}']
    return ','.join(result)
