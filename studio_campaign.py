"""Campaign snapshots and conservative, explainable local editing constraints."""
from datetime import datetime, timezone
import re
import hashlib
import json


def campaign_plan(directory, campaign_id):
    result = directory.detail(campaign_id)
    detail = result.get('data')
    if not detail:
        raise ValueError('Campaign details are unavailable. Load them in Campaigns first.')
    brief = detail.get('description', '')
    public = [line for section in detail.get('instructions', [])
              if not section.get('locked') for line in section['lines']]
    saved = result.get('saved_instructions', {})
    rules = list(dict.fromkeys(public + saved.get('text', '').splitlines()))
    rules = [s.strip() for s in rules if s.strip()]
    text = '\n'.join(rules)
    minimum, maximum, captions, layout = 3.0, 180.0, 'optional', 'both'
    bounded=False;caption_modes=set()
    evidence = []
    # Only explicit timing syntax is actionable. Everything else remains source text.
    for line in rules:
        span = re.search(r'\b(?:between\s+)?(\d+(?:\.\d+)?)\s*(?:-|–|to|and)\s*(\d+(?:\.\d+)?)\s*(?:seconds|secs|s)\b', line, re.I)
        low = re.search(r'\b(?:at least|minimum(?: of)?|min(?:imum)?(?: length)?[: ]+)\s*(\d+(?:\.\d+)?)\s*(?:seconds|secs|s)\b', line, re.I)
        high = re.search(r'\b(?:at most|up to|maximum(?: of)?|max(?:imum)?(?: length)?[: ]+)\s*(\d+(?:\.\d+)?)\s*(?:seconds|secs|s)\b', line, re.I)
        # Hook/reset timing is not the required duration of the entire clip.
        if span and re.search(r'\b(?:first|opening|hook|intro|zoom|transition|every)\b',line[:span.start()],re.I):span=None
        if span:
            minimum=max(minimum,float(span[1]));maximum=min(maximum,float(span[2]));bounded=True;evidence.append(line)
        if low:minimum=max(minimum,float(low[1]));evidence.append(line)
        if high:maximum=min(maximum,float(high[1]));bounded=True;evidence.append(line)
        if re.search(r'\b(?:no|without|do not add) (?:burned[- ]in )?(?:captions|subtitles)\b',line,re.I):
            captions='off';caption_modes.add(captions);evidence.append(line)
        elif re.search(r'\b(?:captions|subtitles) (?:are )?(?:required|mandatory)\b|\b(?:must|always) (?:include|add|use) (?:captions|subtitles)\b',line,re.I):
            captions='required';caption_modes.add(captions);evidence.append(line)
        if re.search(r"\b(?:do not|don't|never) crop\b|\b(?:keep|preserve) (?:the )?(?:entire|full|whole) frame\b",line,re.I):
            layout='fit';evidence.append(line)
    if not bounded and minimum<=60:maximum=60.0
    if len(caption_modes)>1:raise ValueError('Campaign caption rules conflict. Correct the saved instructions before attaching.')
    if not 3 <= minimum <= maximum <= 180:
        raise ValueError('Campaign duration rules conflict or exceed Studio’s 3–180 second range. Correct the saved instructions before attaching.')
    stop=set('the and for with from this that must should video videos clip clips campaign content use your you are have will into not only primary focus'.split())
    # The brief guides topic matching. Restrictions do not become desired topics.
    topic_text=brief
    for line in rules:
        match=re.search(r'\b(?:must feature|must focus on|only clips (?:of|about)|focus on|clips about)\s+(.+)',line,re.I)
        if match:topic_text+=' '+match[1]
    stop.update('also currently supplied available primary older season signature moves sharp reactions personalities exaggerated liners create engaging edits featuring moments funny entertaining unexpected videos youtube instagram tiktok viewers full episodes drive paid clipper clippers approved footage seconds captions subtitles logo frame'.split())
    topics=list(dict.fromkeys(w.lower() for w in re.findall(r'[^\W\d_]{4,}',topic_text) if w.lower() not in stop))[:60]
    return {'id':campaign_id,'title':detail.get('title'),'url':result['source_url'],
            'description':brief,'rules':rules,'checked_at':result.get('checked_at'),
            'saved_rules_at':saved.get('saved_at'),'attached_at':datetime.now(timezone.utc).isoformat(),
            'rules_complete':saved.get('complete') is True,'rule_sources':saved.get('source_urls',[]),
            'rules_hash':hashlib.sha256(json.dumps([brief,rules,saved.get('complete',False),saved.get('source_urls',[])],ensure_ascii=False).encode()).hexdigest(),
            'stale':bool(result.get('stale')),'requirements_locked':bool(detail.get('requirements_locked')),
            'min_seconds':minimum,'max_seconds':maximum,'captions':captions,'layout':layout,
            'topics':topics,'applied_from':list(dict.fromkeys(evidence)),
            'mentioned_hashtags':campaign_hashtags({'description':brief,'rules':rules})}


def topic_match(text, plan):
    words=set(re.findall(r'[^\W\d_]+',text.lower()))
    return [word for word in (plan or {}).get('topics',[]) if word in words]


def check_campaign(plan, moment, captions, variant=None):
    if not plan:return
    duration=moment['end']-moment['start']
    if not plan['min_seconds']-.01 <= duration <= plan['max_seconds']+.01:
        raise ValueError(f"Campaign cut must be {plan['min_seconds']:g}–{plan['max_seconds']:g} seconds. Adjust the moment first.")
    if plan['captions']=='required' and not captions:raise ValueError('This campaign requires captions. Add a transcript and enable captions.')
    if plan['captions']=='off' and captions:raise ValueError('This campaign says no captions. Turn burned captions off.')
    if plan['layout']=='fit' and variant=='crop':raise ValueError('This campaign says preserve the frame. Use the full-frame version.')


def campaign_hashtags(plan):
    """Discover campaign hashtags in descriptions and saved/public rules, normalized to lowercase."""
    if not plan:return []
    text='\n'.join([plan.get('description',''),*plan.get('rules',[]),' '.join(plan.get('mentioned_hashtags',[]))])
    result=[];seen=set()
    for tag in re.findall(r'(?<!\w)#[\w]+',text):
        low=tag.lower()
        if low not in seen:result.append(low);seen.add(low)
    return result



def campaign_platform_handles(plan):
    """Extract required per-platform @handles (YT/IG/TT) from campaign rules."""
    if not plan:
        return {}
    rules = "\n".join([plan.get("description", ""), *(plan.get("rules") or [])])
    found = {}
    patterns = (
        ("youtube", r"(?:youtube|yt)\s*[:\-–]\s*(@[A-Za-z0-9_.-]+)"),
        ("instagram", r"(?:instagram|insta|ig)\s*[:\-–]\s*(@[A-Za-z0-9_.-]+)"),
        ("tiktok", r"(?:tiktok|tt)\s*[:\-–]\s*(@[A-Za-z0-9_.-]+)"),
    )
    for plat, pat in patterns:
        m = re.search(pat, rules, re.I)
        if m:
            found[plat] = m.group(1).rstrip(".,;:")
    return found


def _prepend_handle(text, handle, limit):
    text = str(text or "").strip()
    if not handle or handle.casefold() in text.casefold():
        return text
    if not text:
        return handle[:limit]
    candidate = f"{handle} {text}"
    if len(candidate) <= limit:
        return candidate
    return f"{handle} {text[: max(0, limit - len(handle) - 1)].rstrip()}"

def apply_campaign_hashtags(meta,plan):
    tags=campaign_hashtags(plan)
    plat_handles=campaign_platform_handles(plan)
    rules='\n'.join((plan or {}).get('rules',[]))
    handles=[h for h in ('@lulagranji','@ThePackedLunchAnimatedSeries') if h.casefold() in rules.casefold()]
    pilots=list(dict.fromkeys(re.findall(r'https://youtu\.be/[A-Za-z0-9_-]{11}',rules)))
    required_blocks=[]
    if len(handles)==2 and pilots:
        required_blocks.append('Watch the full pilot on YouTube: '+' | '.join(pilots)+'\nSubscribe to both channels: '+' + '.join(handles)+'.')
    # Generic required caption phrases from campaign rules (e.g. Every clip must include "..." in the caption).
    required_phrases=list(dict.fromkeys(re.findall(r'include\s+"([^"]{4,160})"\s+in\s+(?:the\s+)?caption',rules,re.I)))
    for phrase in required_phrases:
        if all(phrase.casefold() not in blk.casefold() for blk in required_blocks):
            required_blocks.append(phrase)
    req_cta='\n\n'.join(required_blocks).strip()
    if not tags and not plat_handles and not req_cta:
        return meta
    result=dict(meta)

    from content import STOP as _FILLER_TAGS, detect_category_info, lowercase_hashtags
    cat = detect_category_info(
        " ".join([
            str(result.get("youtube_title", "")),
            str(result.get("description", "")),
            str((plan or {}).get("title", "")),
            str((plan or {}).get("description", "")),
            " ".join(tags),
        ])
    )
    cat_bare = [t.lower() for t in cat["tags"]]
    cat_hashes = ["#" + t for t in cat_bare]
    result["youtube_category_id"] = cat["id"]
    result["youtube_category_name"] = cat["name"]

    def ordered(values, drop_filler=False):
        out=[];seen=set()
        for tag in values:
            low=str(tag).lower()
            bare=low.lstrip('#')
            if not bare:continue
            if drop_filler and bare in _FILLER_TAGS:continue
            if low not in seen:out.append(low);seen.add(low)
        return out
    clean_title = re.sub(r'(?<!\w)#[\w]+', '', str(result.get('title') or result.get('youtube_title') or '')).strip()
    defaults={'youtube_description':['#shorts','#viral',*cat_hashes],'instagram_title':['#reelsinstagram','#explorepage',*cat_hashes[:1]]}
    for field,limit in (('description',5000),('youtube_description',5000),('instagram_title',2200),('tiktok_title',2200)):
        value=result.get(field,'') or ''
        existing=[t.lower() for t in re.findall(r'(?<!\w)#[\w]+',value) if t.lstrip('#').casefold() not in _FILLER_TAGS]
        block=ordered(tags+defaults.get(field,[])+existing)
        if field == 'instagram_title':
            block = block[:3]
        stripped_body = re.sub(r'(?<!\w)#[\w]+', '', value).strip()
        if field == 'youtube_description':
            # Preserve any user-edited body text, ensuring mandatory CTA and campaign hashtags are present.
            body_text = stripped_body
            if req_cta and req_cta.casefold() not in body_text.casefold():
                body_text = (body_text + '\n\n' + req_cta).strip() if body_text else req_cta
            caption=lambda: ((body_text + '\n\n') if body_text else '') + ' '.join(block)
        elif field in ('instagram_title', 'tiktok_title'):
            # Preserve edited caption text if present, falling back cleanly to title without IndexError.
            body_lines = [ln.strip() for ln in stripped_body.splitlines() if ln.strip()]
            first_line = body_lines[0] if body_lines else ''
            base_line = first_line or clean_title
            if req_cta and base_line.casefold() == req_cta.casefold():
                base_line = ''
            caption=lambda: ((base_line + ' ') if base_line else '') + ' '.join(block) + (('\n\n' + req_cta) if req_cta and req_cta.casefold() not in base_line.casefold() else '')
        else:
            text=stripped_body
            if req_cta and req_cta.casefold() not in text.casefold():
                text=(text+'\n\n'+req_cta).strip() if text else req_cta
            caption=lambda: ((text+'\n\n') if text else '')+' '.join(block)
        # Drop optional tags first when space is short; never truncate campaign tags.
        while len(caption())>limit and len(block)>len(tags):block.pop()
        if len(caption())>limit:raise ValueError('Campaign hashtags exceed the '+field+' length limit. Shorten the description before adding to the library.')
        result[field]=caption()
    for field,prefix in (('hashtags',[]),('youtube_hashtags',['shorts','viral']),('instagram_hashtags',['reelsinstagram','explorepage'])):
        cleaned_existing=[str(t).lstrip('#').lower() for t in result.get(field,[]) if str(t).lstrip('#').casefold() not in _FILLER_TAGS]
        extra_cat = cat_bare if field == 'youtube_hashtags' else (cat_bare[:1] if field == 'instagram_hashtags' else [])
        merged_tags = ordered([t[1:].lower() for t in tags]+prefix+cleaned_existing+extra_cat)
        result[field] = merged_tags[:3] if field == 'instagram_hashtags' else merged_tags
    # Append up to 2 short lowercase campaign discovery hashtags to YouTube Shorts title when room allows (leaves cover_text untouched).
    yt_title=lowercase_hashtags(str(result.get('youtube_title','')).strip())
    if yt_title and '#' not in yt_title:
        short_tags=[t.lower() for t in tags if len(t)<=18][:2]
        for t in short_tags:
            if len(yt_title)+1+len(t)<=100:
                yt_title=yt_title+' '+t
    if plat_handles:
        yt_h = plat_handles.get('youtube')
        ig_h = plat_handles.get('instagram')
        tt_h = plat_handles.get('tiktok')
        if yt_h:
            yt_title = _prepend_handle(yt_title, yt_h, 100)
            result['youtube_description'] = _prepend_handle(result.get('youtube_description', ''), yt_h, 5000)
        if ig_h:
            result['instagram_title'] = _prepend_handle(result.get('instagram_title', ''), ig_h, 2200)
        if tt_h:
            result['tiktok_title'] = _prepend_handle(result.get('tiktok_title', ''), tt_h, 2200)
        result['campaign_handles'] = plat_handles
    if result.get('instagram_title'):
        from content import sanitize_instagram_caption, INSTAGRAM_MAX_HASHTAGS
        result['instagram_title'] = sanitize_instagram_caption(result['instagram_title'], INSTAGRAM_MAX_HASHTAGS)
    result['youtube_title']=yt_title
    result['campaign_hashtags']=tags
    return result
