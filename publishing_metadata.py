"""Validate owner-selected publishing metadata before external write requests."""
FIELDS=('made_for_kids','ai_generated','paid_promotion','own_brand')


def disclosure_settings(body,current=None):
    result={}
    for field in FIELDS:
        value=body.get(field,(current or {}).get(field,False))
        if value in ('true','false'):value=value=='true'
        if type(value) is not bool:raise ValueError('Choose Yes or No for '+field.replace('_',' ')+'.')
        result[field]=value
    visibility=body.get('visibility',(current or {}).get('visibility','public'))
    if visibility not in ('public','unlisted','private'):raise ValueError('Choose a valid YouTube visibility.')
    result['visibility']=visibility
    return result


def validate_metadata(clip,platform):
    for field in FIELDS:
        if field in clip and type(clip[field]) is not bool:raise ValueError('Saved '+field.replace('_',' ')+' must be Yes or No. Review Edit details.')
    disclosure_settings({},clip)
    m=clip.get('metadata') or {}
    if platform=='youtube':
        title=m.get('youtube_title');description=m.get('youtube_description')
        if not isinstance(title,str) or not title.strip() or len(title)>100 or '<' in title or '>' in title:raise ValueError('YouTube title must be 1–100 characters and cannot contain < or >.')
        if not isinstance(description,str) or len(description.encode('utf-8'))>5000 or '<' in description or '>' in description:raise ValueError('YouTube description must be at most 5,000 UTF-8 bytes and cannot contain < or >.')
        tags=m.get('youtube_hashtags',m.get('hashtags',[]))
        if not isinstance(tags,list) or any(not isinstance(t,str) or not t.strip() for t in tags):raise ValueError('YouTube tags must be a list of non-empty strings.')
        # Spaces cause YouTube to count surrounding quotes against its 500-character tag budget.
        if sum(len(t)+(2 if ' ' in t else 0) for t in tags)+max(0,len(tags)-1)>500:raise ValueError('YouTube tags exceed the 500-character limit. Keep required campaign tags and remove optional tags.')
    elif platform=='instagram':
        caption=m.get('instagram_title')
        if not isinstance(caption,str) or not caption.strip() or len(caption)>2200:raise ValueError('Instagram caption must be 1–2,200 characters.')
