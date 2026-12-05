"""Campaign publishing checks. Text parsing cannot certify the contents of footage."""
import hashlib
import json
import re
import subprocess

from content import probe
from music_beats import music_block_reason
from sound_effects import forbidden
from studio_campaign import campaign_plan, campaign_hashtags
from storage import Vault


def snapshot(directory, clip):
    old=(clip.get('studio_provenance') or {}).get('campaign')
    if not old:return None
    try:
        return campaign_plan(directory,old['id'])
    except Exception:
        # Preserve the saved campaign snapshot if the campaign has rotated off the live listing or cannot be refreshed.
        return old


def inspect(store, directory, clip, platform):
    provenance = clip.get('studio_provenance') or {}
    if clip.get('origin') == 'google-drive' or (not provenance.get('source_id') and not provenance.get('export_id')):
        return {'required': False, 'errors': [], 'review_items': [], 'approved': True}
    plan=snapshot(directory,clip)
    if not plan:return {'required':False,'errors':[],'review_items':[],'approved':True}
    errors=[]
    if not plan.get('rules_complete'):
        errors.append('Complete campaign documents have not been saved. Open Campaigns, read every rules/reference document and save the full instructions; a short public description is insufficient.')
    # Read and decode the whole actual export, not just its opening frame/header.
    try:
        info=probe(clip['video'])
        with open(clip['video'],'rb') as f:digest=hashlib.file_digest(f,'sha256').hexdigest()
        decoded=subprocess.run(['ffmpeg','-v','error','-xerror','-nostdin','-i',clip['video'],'-f','null','-'],capture_output=True,timeout=90)
        if decoded.returncode:errors.append('The full video/audio decode failed. Re-export before posting.')
    except (OSError,ValueError,subprocess.TimeoutExpired):
        errors.append('The exported video cannot be read. Prepare the file again.');info={};digest=None
    text='\n'.join(plan.get('rules',[]));meta=clip.get('metadata',{})
    duration=info.get('duration',0)
    if not plan['min_seconds']-.01<=duration<=plan['max_seconds']+.01:
        errors.append(f"Campaign requires {plan['min_seconds']:g}–{plan['max_seconds']:g} seconds; export is {duration:g}s.")
    if re.search(r'9\s*:\s*16',text) and abs(info.get('width',0)/max(1,info.get('height',0))-9/16)>.015:
        errors.append('Campaign requires a vertical 9:16 export.')
    caption=meta.get({'youtube':'youtube_description','instagram':'instagram_title','tiktok':'tiktok_title'}[platform],'')
    present={t.casefold() for t in re.findall(r'(?<!\w)#[\w]+',caption)}
    missing=[t for t in campaign_hashtags(plan) if t.casefold() not in present]
    if missing:errors.append('Missing campaign hashtags: '+' '.join(missing))
    if re.search(r'no x\b|posting on x',text,re.I) and platform not in ('youtube','instagram','tiktok'):
        errors.append('This campaign does not allow that platform.')
    # These named attribution requirements come from the saved full brief, not assumptions.
    handles=[h for h in ('@lulagranji','@ThePackedLunchAnimatedSeries') if h.casefold() in text.casefold()]
    if handles:
        if any(h.casefold() not in caption.casefold() for h in handles):errors.append('Caption must attribute both official YouTube channels: '+' + '.join(handles))
        if not re.search(r'full (?:pilot|episode)',caption,re.I) or not re.search(r'\bsubscrib',caption,re.I):errors.append('Add the required full-pilot and subscribe-to-both-channels CTA.')
        pilots=re.findall(r'https://youtu\.be/[A-Za-z0-9_-]{11}',text)
        if pilots and not any(u in caption for u in pilots):errors.append('Include an official full-pilot link from the campaign rules.')
        if platform=='youtube' and clip.get('made_for_kids') is True:errors.append('This adult-animation campaign must not be marked made for kids.')
    provenance=clip.get('studio_provenance') or {};export=None
    with store.connect() as db:
        row=db.execute('SELECT body FROM studio WHERE id=?',(provenance.get('source_id'),)).fetchone()
    if row:
        source=json.loads(row['body'])
        export=next((e for e in source.get('exports',[]) if e['id']==provenance.get('export_id')),None)
    if clip.get('background_music') and music_block_reason(plan):
        errors.append('Clip contains added background music prohibited by this campaign. Open Music and click Remove music to restore original audio.')
    if platform == 'instagram' and (clip.get('instagram_audio') or {}).get('enabled') and music_block_reason(plan):
        errors.append('Instagram trending audio is prohibited by this campaign. Disable Instagram trending audio in Music before posting.')
    if not export:errors.append('Original Studio export evidence is missing; re-export with this campaign attached.')
    else:
        moment=export.get('moment',{})
        if moment.get('music') and music_block_reason(plan):errors.append('Export contains added music prohibited by this campaign. Re-render with source audio only.')
        if moment.get('sfx') and forbidden(plan):errors.append('Export contains outside sound effects prohibited by this campaign. Re-render without them.')
        if plan['captions']=='required' and not export.get('captions'):errors.append('Campaign requires captions; re-render with captions.')
        if plan['captions']=='off' and export.get('captions'):errors.append('Campaign prohibits captions; re-render without captions.')
        if plan['layout']=='fit' and provenance.get('variant')=='crop':errors.append('Campaign requires the full frame. Use the full-frame export.')
    items=[{'id':'full_review','text':'I watched the entire exported clip with audio and checked every saved campaign rule, including faithful captions/titles, visual quality and any spoiler/character restrictions.'},
           {'id':'assets_release','text':'The source is an approved campaign asset, released for this use, and the selected account is allowed. I checked the full reference materials, not only the public description.'}]
    if handles:
        items.append({'id':'attribution','text':'I checked the official pilot destination and both channel attributions. Where supported I will use approved clickable links/tags; on Shorts I checked the authorized related-video option. A pasted URL alone may not be clickable.'})
        items.append({'id':'account_requirements','text':'The posting accounts satisfy the campaign follow requirements on Instagram and TikTok (ClipHaus, Peter and James), and I checked the organic engagement and adult-audience rules.'})
    # Bind human review to real bytes, all current metadata/disclosures, export evidence,
    # destination and rule revision. No approval is carried over to a changed file.
    account_id=Vault(store.directory).get(platform,{}).get('id') if platform!='tiktok' else None
    compliance_settings={'instagram_auto_trending_audio':bool(store.settings().get('instagram_auto_trending_audio',False))} if platform=='instagram' else {}
    binding=[plan['rules_hash'],digest,meta,platform,account_id,export,
             {k:clip.get(k) for k in ('made_for_kids','visibility','ai_generated','paid_promotion','own_brand','cover','cover_time','instagram_cover_url')},compliance_settings]
    key=hashlib.sha256(json.dumps(binding,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    review=(clip.get('campaign_reviews') or {}).get(platform,{})
    approved=not errors and review.get('key')==key and all(review.get('checks',{}).get(i['id']) is True for i in items)
    return {'required':True,'campaign':plan,'errors':errors,'review_items':items,'key':key,'approved':approved,'reviewed_at':review.get('reviewed_at') if approved else None}


def require(store,directory,clip,platform):
    result=inspect(store,directory,clip,platform)
    if result['errors']:raise ValueError('Campaign check: '+' '.join(result['errors']))
    if not result['approved']:raise ValueError('Campaign check: open Campaign review in the Video Library and review this exact export against the complete rules before posting/downloading.')
    return result
