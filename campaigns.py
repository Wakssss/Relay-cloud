"""Read-only Content Rewards and Vyro public campaign listings; no account or submission access."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from html import unescape as html_unescape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit

import requests
from flask import abort,jsonify,send_file,request

BASE='https://contentrewards.com'
DISCOVER=BASE+'/c/discover/clipping'
VYRO_BASE='https://vyro.com'
VYRO_DISCOVER=VYRO_BASE+'/campaigns'
CR_ID=re.compile(r'^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$')
VYRO_SLUG=re.compile(r'^[A-Za-z0-9_-]{3,140}$')
VYRO_ID=re.compile(r'^vyro_[A-Za-z0-9_-]{3,140}$')
ID=re.compile(r'^(?:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|vyro_[A-Za-z0-9_-]{3,140})$')
ALLOWED_THUMB_HOSTS=frozenset({'crusercontent.com','cdn.vyro.com','vyro.com'})
VYRO_PLATFORM_MAP={
    'youtube':'YouTube',
    'instagram':'Instagram',
    'tiktok':'TikTok',
    'x':'X',
    'twitter':'X',
}


def _env_flag(name, default=True):
    raw = str(os.environ.get(name, '')).strip().lower()
    if not raw:
        return default
    return raw not in ('0', 'false', 'no', 'off', 'disabled')


def third_party_campaign_flags():
    """Instant Render kill-switches for 3rd-party campaign feeds."""
    master = _env_flag('ENABLE_THIRD_PARTY_CAMPAIGNS', True)
    return {
        'master': master,
        'content_rewards': master and _env_flag('ENABLE_CONTENT_REWARDS', True),
        'vyro': master and _env_flag('ENABLE_VYRO', True),
        'noisy': master and _env_flag('ENABLE_NOISY', True),
    }


def is_vyro_id(campaign_id):
    return bool(isinstance(campaign_id,str) and VYRO_ID.fullmatch(campaign_id))


def vyro_slug(campaign_id):
    return campaign_id[5:] if is_vyro_id(campaign_id) else None


def thumbnail_url(value):
    if not isinstance(value,str):return None
    try:
        u=urlsplit(value)
        if u.scheme=='https' and (u.hostname or '').lower() in ALLOWED_THUMB_HOSTS and not u.username and not u.password and u.port in (None,443):return value
    except ValueError:pass
    return None


class PublicPage(HTMLParser):
    def __init__(self):
        super().__init__();self.cards=[];self.card=None;self.skip=0;self.ld=False;self.buffer='';self.structured=[];self.text=[]

    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag in ('script','style'):
            self.skip+=1
            if tag=='script':self.ld=a.get('type')=='application/ld+json'
        if self.skip:return
        if tag=='a' and a.get('aria-label','').startswith('Preview '):
            path=a.get('href','').split('?')[0]
            id=path.removeprefix('/c/campaigns/')
            if path.startswith('/c/campaigns/') and CR_ID.fullmatch(id):
                self.card={'id':id,'title':a['aria-label'][8:],'url':BASE+path,'tokens':[],'platforms':[],'thumbnail_url':None}
        if self.card and tag=='img' and not self.card['thumbnail_url']:
            self.card['thumbnail_url']=thumbnail_url(a.get('src'))
        if self.card and tag=='svg' and a.get('aria-label') in ('YouTube','Instagram','TikTok','X'):
            self.card['platforms'].append(a['aria-label'])

    def handle_endtag(self,tag):
        if tag=='script' and self.ld:
            try:self.structured.extend(json.loads(self.buffer).get('@graph',[]))
            except (ValueError,AttributeError):pass
            self.buffer='';self.ld=False
        if tag in ('script','style'):self.skip=max(0,self.skip-1)
        if tag=='a' and self.card:
            self.cards.append(self.card);self.card=None

    def handle_data(self,data):
        if self.ld:self.buffer+=data
        if self.skip:return
        text=' '.join(data.split())
        if text:
            self.text.append(text)
            if self.card:self.card['tokens'].append(text)


_USD_NUM_RE = re.compile(r'\$?\s*([\d,]+(?:\.\d+)?)\s*([kKmM])?')


def _parse_usd_token(token):
    if isinstance(token, (int, float)):
        return float(token)
    if not isinstance(token, str):
        return None
    m = _USD_NUM_RE.search(token.strip())
    if not m:
        return None
    try:
        val = float(m.group(1).replace(',', ''))
    except ValueError:
        return None
    suffix = (m.group(2) or '').lower()
    if suffix == 'k':
        val *= 1_000.0
    elif suffix == 'm':
        val *= 1_000_000.0
    return val


def has_zero_budget_left(item):
    """Return True when a campaign has $0 (or <=0) remaining budget and should not be displayed."""
    if not isinstance(item, dict):
        return False
    rem = item.get('budget_remaining')
    if isinstance(rem, (int, float)):
        return float(rem) <= 0.0

    status = str(item.get('status') or '').strip().lower()
    if status in ('budget full', 'depleted', 'sold out', 'out of budget'):
        return True

    pct = item.get('budget_percent')
    if isinstance(pct, (int, float)) and float(pct) >= 100.0:
        return True

    for field in ('money_left', 'budget_display'):
        text = str(item.get(field) or '').strip()
        if not text:
            continue
        if re.match(r'^\$?0+(?:\.0+)?\s*(?:left|remaining)\b', text, re.I):
            return True
        if re.search(r'\b(?:budget\s*full|0\s*left|\$0(?:\.0+)?\s*left)\b', text, re.I):
            return True

    # Content Rewards format: "$spent / $total" (without "left") -> spent >= total means $0 left
    bdisp = str(item.get('budget_display') or '').strip()
    if bdisp and 'left' not in bdisp.lower() and '/' in bdisp:
        m = re.search(r'(\$[\d.,]+[kKmM]?)\s*/\s*(\$[\d.,]+[kKmM]?)', bdisp)
        if m:
            spent = _parse_usd_token(m.group(1))
            total = _parse_usd_token(m.group(2))
            if total is not None and total <= 0:
                return True
            if spent is not None and total is not None and spent >= total:
                return True

    return False


def parse_listing(html):
    p=PublicPage();p.feed(html);found={}
    for c in p.cards:
        t=c.pop('tokens');title=c['title']
        if title not in t:continue
        pos=t.index(title);before=t[:pos];after=t[pos+1:]
        c['organizer']=before[0] if before else 'Not listed'
        c['listed_age']=next((s for s in before if re.fullmatch(r'\d+[a-z]+',s)),None)
        c['platforms']=list(dict.fromkeys(c['platforms']))
        raw=' '.join(after)
        raw_clean=re.sub(r'[\u2066-\u2069]','',raw)
        rate=re.search(r'\$[\d.,]+\s*(?:[–-]\s*\$?[\d.,]+\s*)?/\s*1[Kk]|\$[\d.,]+[KkMm]?\s+pool',raw_clean)
        c['rate']=rate.group(0) if rate else None
        budget=re.search(r'(\$[\d.,]+[KkMm]?)\s*/\s*(\$[\d.,]+[KkMm]?)',raw_clean)
        c['budget_display']=' / '.join(budget.groups()) if budget else None
        if budget:
            spent_val=_parse_usd_token(budget.group(1))
            total_val=_parse_usd_token(budget.group(2))
            if spent_val is not None and total_val is not None and total_val >= 0:
                c['budget_total']=round(total_val,2)
                c['budget_remaining']=round(max(0.0,total_val-spent_val),2)
        # Keep source wording and unknowns; no inferred earnings or deadline.
        c['listing_summary']=raw_clean
        c['source']='content_rewards'
        c['source_label']='Content Rewards'
        found[c['id']]=c
    if not found:raise ValueError('The public listing could not be read. Open Content Rewards to check availability.')
    return list(found.values())


def parse_detail(html):
    p=PublicPage();p.feed(html)
    service=next((x for x in p.structured if x.get('@type')=='Service'),None)
    if not service:raise ValueError('Public campaign details are unavailable. Open the original campaign page.')
    text=p.text
    start=text.index(service['name']) if service.get('name') in text else 0
    end=text.index('Top clippers') if 'Top clippers' in text else min(len(text),start+180)
    public=text[start:end]
    status=next((v for v in public if v in ('Accepting clips','Paused','Ended','Closed','Not accepting clips')),None)
    payouts=[]
    for i,value in enumerate(public):
        if value not in ('YouTube','Instagram','TikTok','X'):continue
        fields={};section=public[i+1:i+8]
        for j,label in enumerate(section[:-1]):
            if label in ('Per 1K views','Min payout','Max payout') and section[j+1].startswith('$'):
                fields[label]=section[j+1]
        if fields:payouts.append({'platform':value,'fields':fields})
    images=service.get('image',[])
    if isinstance(images,str):images=[images]
    return {'thumbnail_url':next((thumbnail_url(v) for v in images if thumbnail_url(v)),None),'title':service.get('name'),'description':service.get('description',''),'status':status,
            'payouts':payouts,'public_details':public,'requirements_locked':'Visible once you join' in public,
            'deadline':None,'instructions':public_instructions(public,service.get('description','')),
            'source':'content_rewards','source_label':'Content Rewards'}


def public_instructions(public,description):
    """Keep source wording; never guess requirements hidden behind membership."""
    sections=[]
    if description:sections.append({'heading':'Campaign brief','lines':[description]})
    headings={'rules','campaign rules','instructions','campaign instructions','requirements','creator requirements','content requirements','guidelines','content guidelines','reference materials'}
    boundaries=headings|{'top clippers','budget','join campaign','payouts','platforms'}
    for i,line in enumerate(public):
        if line.lower().rstrip(':') not in headings:continue
        lines=[]
        for value in public[i+1:]:
            if value.lower().rstrip(':') in boundaries:break
            lines.append(value)
        locked=any('visible once you join' in v.lower() or 'join to unlock' in v.lower() for v in lines)
        sections.append({'heading':line,'lines':[] if locked else lines,'locked':locked})
    return sections


def _extract_next_f(html):
    chunks=re.findall(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)',html)
    out=[]
    for chunk in chunks:
        try:out.append(json.loads('"'+chunk+'"'))
        except ValueError:pass
    return '\n'.join(out)


def _format_usd(value,decimals=None):
    try:num=float(value)
    except (TypeError,ValueError):return None
    if decimals is not None:
        return f'${num:,.{decimals}f}'
    if abs(num-round(num))<1e-6:
        return f'${int(round(num)):,}'
    return f'${num:,.2f}'


def _relative_age(iso_str):
    if not isinstance(iso_str,str) or not iso_str.strip():return None
    try:
        dt=datetime.fromisoformat(iso_str.replace('Z','+00:00'))
        if dt.tzinfo is None:dt=dt.replace(tzinfo=timezone.utc)
        secs=max(60,int((datetime.now(timezone.utc)-dt).total_seconds()))
    except ValueError:return None
    mins=secs//60
    if mins<60:return f'{mins}m'
    hours=mins//60
    if hours<24:return f'{hours}h'
    days=hours//24
    if days<14:return f'{days}d'
    weeks=days//7
    if weeks<8:return f'{weeks}w'
    months=max(1,days//30)
    return f'{months}mo'


_AGE_TOKEN_RE=re.compile(r'^\s*(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|weeks|mo|mon|month|months|y|yr|yrs|year|years)\b',re.I)


def campaign_age_seconds(item,now=None):
    """Return campaign age in seconds (smaller = newer), or None if release date/age is unknown."""
    if not isinstance(item,dict):return None
    ref=now or datetime.now(timezone.utc)
    for key in ('start_date','created_at','createdAt','startDate','published_at'):
        val=item.get(key)
        if isinstance(val,str) and val.strip():
            try:
                dt=datetime.fromisoformat(val.strip().replace('Z','+00:00'))
                if dt.tzinfo is None:dt=dt.replace(tzinfo=timezone.utc)
                return max(0.0,(ref-dt).total_seconds())
            except ValueError:
                pass
    raw_age=str(item.get('listed_age') or '').strip().lower()
    if raw_age:
        if 'just now' in raw_age or raw_age in ('now','new','today'):
            return 60.0
        if 'yesterday' in raw_age:
            return 86400.0
        m=_AGE_TOKEN_RE.match(raw_age)
        if m:
            num=float(m.group(1));unit=m.group(2).lower()
            if unit.startswith('mo'):mult=30*86400
            elif unit.startswith('y'):mult=365*86400
            elif unit.startswith('w'):mult=7*86400
            elif unit.startswith('d'):mult=86400
            elif unit.startswith('h'):mult=3600
            elif unit.startswith('m'):mult=60
            else:mult=1
            return max(0.0,num*mult)
    return None


def sort_campaigns_newest(items):
    """Sort campaigns with newest released on top and older descending downward; stamps age_hours."""
    now=datetime.now(timezone.utc)
    enriched=[]
    for idx,item in enumerate(items or []):
        row=dict(item)
        secs=campaign_age_seconds(row,now=now)
        row['age_hours']=round(secs/3600.0,2) if secs is not None else None
        enriched.append((secs if secs is not None else float('inf'),idx,row))
    enriched.sort(key=lambda t:(t[0],t[1]))
    return [t[2] for t in enriched]


def _vyro_platforms(raw_platforms):
    out=[]
    for p in (raw_platforms or []):
        key=str(p or '').strip().lower()
        mapped=VYRO_PLATFORM_MAP.get(key)
        if mapped and mapped not in out:out.append(mapped)
    return out


def _vyro_rate_text(raw):
    pm=raw.get('payoutModel') if isinstance(raw.get('payoutModel'),dict) else {}
    model=str(pm.get('model') or 'CPM').upper()
    headline=raw.get('headlineRate')
    pay_rate=pm.get('payRate')
    plat_rates=pm.get('platformRates') if isinstance(pm.get('platformRates'),dict) else {}
    numeric_rates=[]
    for val in plat_rates.values():
        if isinstance(val,(int,float)):numeric_rates.append(float(val))
        elif isinstance(val,dict):
            for k in ('payRate','rate','cpm'):
                if isinstance(val.get(k),(int,float)):
                    numeric_rates.append(float(val[k]));break
    if raw.get('headlineRateIsRange') and len(numeric_rates)>=2:
        lo,hi=min(numeric_rates),max(numeric_rates)
        if abs(hi-lo)>1e-6:
            return f'{_format_usd(lo)}–{_format_usd(hi)} / 1K',float(hi)
    rate_num=headline if isinstance(headline,(int,float)) else (pay_rate if isinstance(pay_rate,(int,float)) else None)
    if rate_num is None:return None,None
    suffix='/ 1K' if model in ('CPM','RPM','PER_VIEW','VIEWS') else f'({model})'
    return f'{_format_usd(rate_num)} {suffix}'.strip(),float(rate_num)


def _vyro_status(raw):
    status_id=str(((raw.get('status') or {}).get('id') if isinstance(raw.get('status'),dict) else '') or 'active').strip().lower()
    is_locked=bool(raw.get('isLocked'))
    bud=raw.get('budget') if isinstance(raw.get('budget'),dict) else {}
    rem=bud.get('remaining')
    if status_id in ('ended','completed','closed'):return 'Ended'
    if status_id=='paused':return 'Paused'
    if is_locked:return 'Locked'
    if isinstance(rem,(int,float)) and rem<=0:return 'Budget Full'
    return 'Accepting clips'


def _build_vyro_detail(raw):
    slug=str(raw.get('slug') or '').strip()
    title=str(raw.get('name') or slug).strip()
    ws=raw.get('workspace') if isinstance(raw.get('workspace'),dict) else {}
    disp=raw.get('displayOption') if isinstance(raw.get('displayOption'),dict) else {}
    org=str(ws.get('name') or 'Vyro').strip()
    thumb=thumbnail_url(disp.get('workspaceImage')) or thumbnail_url(ws.get('image'))
    targeting=raw.get('targeting') if isinstance(raw.get('targeting'),dict) else {}
    platforms=_vyro_platforms(targeting.get('platforms'))
    rate_str,rate_num=_vyro_rate_text(raw)
    bud=raw.get('budget') if isinstance(raw.get('budget'),dict) else {}
    rem=bud.get('remaining')
    total=bud.get('value')
    status=_vyro_status(raw)
    req=raw.get('requirements') if isinstance(raw.get('requirements'),dict) else {}
    media=raw.get('media') if isinstance(raw.get('media'),dict) else {}

    req_lines=[]
    txt=req.get('text') if isinstance(req.get('text'),dict) else {}
    tags=[str(t).strip() for t in (txt.get('hashtags') or []) if str(t).strip()]
    ftc_tags=[str(t).strip() for t in (txt.get('ftcDisclosureHashtags') or []) if str(t).strip()]
    if tags:req_lines.append('Required hashtags: '+' '.join(tags))
    if ftc_tags:req_lines.append('FTC disclosure hashtags: '+' '.join(ftc_tags))
    vid=req.get('video') if isinstance(req.get('video'),dict) else {}
    if isinstance(vid.get('minLength'),(int,float)) and vid['minLength']>0:
        req_lines.append(f"Minimum length: {vid['minLength']:g} seconds")
    if isinstance(vid.get('maxLength'),(int,float)) and vid['maxLength']>0:
        req_lines.append(f"Maximum length: {vid['maxLength']:g} seconds")
    if isinstance(req.get('minViewsPerClip'),(int,float)) and req['minViewsPerClip']>0:
        req_lines.append(f"Minimum views per clip: {int(req['minViewsPerClip']):,}")
    subs=req.get('subtitles') if isinstance(req.get('subtitles'),dict) else {}
    if subs.get('required') is True:
        req_lines.append('Subtitles are required')
    social=req.get('socialAccount') if isinstance(req.get('socialAccount'),dict) else {}
    if social.get('requireFreshProfile') is True:
        req_lines.append('Requires fresh creator profile')
    formats=req.get('formats') if isinstance(req.get('formats'),list) else []
    fmt_names=[str(f.get('type')).replace('_',' ').title() for f in formats if isinstance(f,dict) and f.get('type')]
    if fmt_names:req_lines.append('Formats: '+', '.join(dict.fromkeys(fmt_names)))
    collab=req.get('collaboration') if isinstance(req.get('collaboration'),dict) else {}
    if collab.get('allowCollabAndTagging') is False:
        req_lines.append('No collab posts or account tagging')
    if collab.get('allowStoryPosts') is False:
        req_lines.append('No Story posts')

    media_urls=[]
    for item in (media.get('links') or []):
        u=item.get('url') if isinstance(item,dict) else (item if isinstance(item,str) else '')
        if isinstance(u,str) and u.startswith(('http://','https://')) and u not in media_urls:
            media_urls.append(u)
    audio=req.get('audio') if isinstance(req.get('audio'),dict) else {}
    for item in (audio.get('links') or []):
        u=item.get('url') if isinstance(item,dict) else (item if isinstance(item,str) else '')
        if isinstance(u,str) and u.startswith(('http://','https://')) and u not in media_urls:
            media_urls.append(u)
    logo=req.get('logo') if isinstance(req.get('logo'),dict) else {}
    for u in (logo.get('urls') or []):
        if isinstance(u,str) and u.startswith(('http://','https://')) and u not in media_urls:
            media_urls.append(u)

    end_date=raw.get('endDate') if isinstance(raw.get('endDate'),str) else None
    start_date=raw.get('startDate') or raw.get('createdAt')
    desc_parts=[f'{org} clipping campaign on Vyro.']
    if rate_str:desc_parts.append(f'Payout: {rate_str}.')
    if isinstance(rem,(int,float)) and isinstance(total,(int,float)):
        desc_parts.append(f'Budget remaining: {_format_usd(rem)} of {_format_usd(total)}.')
    if end_date:desc_parts.append(f'Ends: {end_date[:10]}.')
    if raw.get('isLocked'):desc_parts.append('Currently locked on Vyro (invite or cap reached).')
    description=' '.join(desc_parts)

    instructions=[{'heading':'Campaign brief','lines':[description],'locked':False}]
    if req_lines:
        instructions.append({'heading':'Vyro public requirements','lines':req_lines,'locked':False})
    if media_urls:
        instructions.append({'heading':'Reference materials','lines':media_urls,'locked':False})

    payouts=[]
    for plat in platforms:
        if rate_str:payouts.append({'platform':plat,'fields':{'Per 1K views':rate_str}})

    public_details=[title,org,status]
    if rate_str:public_details.append(rate_str)
    public_details.extend(req_lines)
    public_details.extend(media_urls)

    return {
        'thumbnail_url':thumb,
        'title':title,
        'organizer':org,
        'description':description,
        'status':status,
        'payouts':payouts,
        'public_details':public_details,
        'requirements_locked':bool(raw.get('isLocked')),
        'deadline':end_date,
        'start_date':start_date,
        'instructions':instructions,
        'source':'vyro',
        'source_label':'Vyro',
        'vyro_locked':bool(raw.get('isLocked')),
        'vyro_type':str(raw.get('type') or 'clipping'),
        'budget_remaining':float(rem) if isinstance(rem,(int,float)) else None,
        'budget_total':float(total) if isinstance(total,(int,float)) else None,
        'headline_rate':rate_num,
    }


def parse_vyro_page(html):
    text=_extract_next_f(html)
    decoder=json.JSONDecoder()
    raw_list=None
    meta={}
    m=re.search(r'"initialPage"\s*:\s*\{',text)
    if m:
        try:
            page_obj,_=decoder.raw_decode(text,m.end()-1)
            if isinstance(page_obj,dict) and isinstance(page_obj.get('data'),list):
                raw_list=page_obj['data']
                meta=page_obj.get('meta') if isinstance(page_obj.get('meta'),dict) else {}
        except ValueError:
            raw_list=None
    if raw_list is None:
        hit=text.find('"headlineRate":')
        if hit!=-1:
            cur=hit
            for _ in range(30):
                cur=text.rfind('[',0,cur)
                if cur==-1:break
                try:
                    cand,_=decoder.raw_decode(text,cur)
                    if isinstance(cand,list) and cand and isinstance(cand[0],dict) and 'slug' in cand[0]:
                        raw_list=cand;break
                except ValueError:continue
    if raw_list is None:
        raise ValueError('The public Vyro listing could not be read. Open Vyro to check availability.')

    items=[];raw_by_id={}
    for raw in raw_list:
        if not isinstance(raw,dict):continue
        slug=str(raw.get('slug') or '').strip()
        if not VYRO_SLUG.fullmatch(slug):continue
        cid='vyro_'+slug
        ws=raw.get('workspace') if isinstance(raw.get('workspace'),dict) else {}
        disp=raw.get('displayOption') if isinstance(raw.get('displayOption'),dict) else {}
        targeting=raw.get('targeting') if isinstance(raw.get('targeting'),dict) else {}
        bud=raw.get('budget') if isinstance(raw.get('budget'),dict) else {}
        rem=bud.get('remaining')
        total=bud.get('value')
        rate_str,rate_num=_vyro_rate_text(raw)
        if isinstance(rem,(int,float)) and isinstance(total,(int,float)):
            budget_display=f'{_format_usd(rem)} left / {_format_usd(total)}'
            money_left=f'{_format_usd(rem)} left of {_format_usd(total)}'
        elif isinstance(total,(int,float)):
            budget_display=f'{_format_usd(total)} pool'
            money_left=budget_display
        else:
            budget_display=None;money_left=None
        start_date=raw.get('startDate') or raw.get('createdAt')
        end_date=raw.get('endDate') if isinstance(raw.get('endDate'),str) else None
        status=_vyro_status(raw)
        item={
            'id':cid,
            'slug':slug,
            'title':str(raw.get('name') or slug).strip(),
            'organizer':str(ws.get('name') or 'Vyro').strip(),
            'url':VYRO_BASE+'/campaigns/'+slug,
            'thumbnail_url':thumbnail_url(disp.get('workspaceImage')) or thumbnail_url(ws.get('image')),
            'platforms':_vyro_platforms(targeting.get('platforms')),
            'rate':rate_str,
            'pay_rate':rate_str,
            'budget_display':budget_display,
            'money_left':money_left,
            'budget_remaining':float(rem) if isinstance(rem,(int,float)) else None,
            'budget_total':float(total) if isinstance(total,(int,float)) else None,
            'headline_rate':rate_num,
            'listed_age':_relative_age(start_date),
            'start_date':start_date,
            'end_date':end_date,
            'status':status,
            'vyro_locked':bool(raw.get('isLocked')),
            'vyro_type':str(raw.get('type') or 'clipping'),
            'listing_summary':' · '.join(p for p in (rate_str,money_left,status) if p),
            'source':'vyro',
            'source_label':'Vyro',
        }
        items.append(item)
        raw_by_id[cid]=raw
    return items,raw_by_id,meta


def parse_vyro_listing(html):
    items,_,_=parse_vyro_page(html)
    return items


def parse_vyro_detail_page(html,slug):
    # Fallback when a Vyro campaign rotated off the active directory page.
    m_title=re.search(r'<title[^>]*>(.*?)</title>',html,re.S|re.I)
    raw_title=html_unescape(m_title.group(1)).strip() if m_title else slug
    title=re.sub(r'^Vyro\s*\|\s*','',raw_title,flags=re.I)
    title=re.sub(r'\s+Campaign$','',title,flags=re.I).strip() or slug
    body=re.sub(r'<script.*?</script>',' ',html,flags=re.S|re.I)
    body=re.sub(r'<style.*?</style>',' ',body,flags=re.S|re.I)
    lines=[html_unescape(' '.join(line.split())).strip() for line in re.sub(r'<[^>]+>','\n',body).splitlines()]
    lines=[l for l in lines if l]
    if 'Back to campaigns' in lines:
        idx=lines.index('Back to campaigns')
        lines=lines[idx+1:idx+40]
    rate=next((l for l in lines if l.startswith('$')),None)
    desc=f'Vyro campaign ({title}). Open Vyro for the latest payout rate and join requirements.'
    return {
        'thumbnail_url':None,
        'title':title,
        'description':desc,
        'status':'Active',
        'payouts':[{'platform':'All','fields':{'Payout':rate}}] if rate else [],
        'public_details':lines,
        'requirements_locked':False,
        'deadline':None,
        'instructions':[{'heading':'Campaign brief','lines':[desc],'locked':False}],
        'source':'vyro',
        'source_label':'Vyro',
    }


def fetch_public(url):
    # The caller constructs fixed-origin URLs from validated directory IDs.
    with requests.get(url,headers={'User-Agent':'CutVelo/8 (public campaign reader)'},timeout=(5,20),stream=True,allow_redirects=False) as r:
        r.raise_for_status()
        if r.status_code!=200 or 'text/html' not in r.headers.get('Content-Type',''):raise ValueError('The campaign site did not return a public page.')
        chunks=[];size=0
        for chunk in r.iter_content(65536):
            size+=len(chunk)
            if size>5*1024**2:raise ValueError('The campaign page is too large to read.')
            chunks.append(chunk)
        return b''.join(chunks).decode('utf-8')


class CampaignDirectory:
    def __init__(self,store,fetch=fetch_public):
        self.store=store;self.fetch=fetch;self.lock=threading.RLock()
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS campaign_cache (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS campaign_instructions (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS campaign_instruction_history (campaign_id TEXT, saved_at TEXT, body TEXT NOT NULL)')

    def cached(self,key):
        with self.store.connect() as db:r=db.execute('SELECT body FROM campaign_cache WHERE id=?',(key,)).fetchone()
        return json.loads(r['body']) if r else None

    def _put_cache(self,key,payload):
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO campaign_cache VALUES (?,?)',(key,json.dumps(payload)))

    def read(self,key,url,parser,ttl,force=False,site_label='Content Rewards'):
        with self.lock:
            old=self.cached(key);now=datetime.now(timezone.utc)
            age=(now-datetime.fromisoformat(old['checked_at'])).total_seconds() if old and old.get('schema')==2 else float('inf')
            if old and (age<60 or (not force and age<ttl)):return {**old,'stale':False,'error':None}
            try:
                result={'data':parser(self.fetch(url)),'checked_at':now.isoformat(),'source_url':url,'schema':2}
                self._put_cache(key,result)
                return {**result,'stale':False,'error':None}
            except Exception:
                message=f'Could not refresh {site_label}. Check the original site; previously saved information may have changed.'
                if old:return {**old,'stale':True,'error':message}
                return {'data':[] if key in ('listing','vyro_listing') else None,'checked_at':None,'source_url':url,'stale':True,'error':message}

    def listing_cr(self,force=False):
        res=self.read('listing',DISCOVER,parse_listing,900,force,site_label='Content Rewards')
        items=[]
        for item in (res.get('data') or []):
            row=dict(item)
            row.setdefault('source','content_rewards')
            row.setdefault('source_label','Content Rewards')
            items.append(row)
        return {**res,'data':items}

    def listing_vyro(self,force=False):
        with self.lock:
            old=self.cached('vyro_listing');now=datetime.now(timezone.utc)
            age=(now-datetime.fromisoformat(old['checked_at'])).total_seconds() if old and old.get('schema')==2 else float('inf')
            if old and (age<60 or (not force and age<900)):
                return {**old,'stale':False,'error':None}
            try:
                items,raw_by_id,meta=parse_vyro_page(self.fetch(VYRO_DISCOVER))
                seen={c['id'] for c in items}
                total_pages=min(5,int(((meta.get('page') or {}).get('totalPages') or 1)))
                for page_num in range(2,total_pages+1):
                    try:
                        p_items,p_raw,_=parse_vyro_page(self.fetch(f'{VYRO_DISCOVER}?page={page_num}'))
                        for c in p_items:
                            if c['id'] not in seen:
                                seen.add(c['id']);items.append(c)
                        raw_by_id.update(p_raw)
                    except Exception:
                        break
                checked_at=now.isoformat()
                result={'data':items,'checked_at':checked_at,'source_url':VYRO_DISCOVER,'schema':2}
                self._put_cache('vyro_listing',result)
                # Cache rich Vyro public detail snapshots (hashtags, min length, footage links, budget)
                for cid,raw in raw_by_id.items():
                    det={'data':_build_vyro_detail(raw),'checked_at':checked_at,'source_url':VYRO_BASE+'/campaigns/'+raw['slug'],'schema':2}
                    self._put_cache('detail:'+cid,det)
                return {**result,'stale':False,'error':None}
            except Exception:
                message='Could not refresh Vyro. Check vyro.com/campaigns; previously saved information may have changed.'
                if old:return {**old,'stale':True,'error':message}
                return {'data':[],'checked_at':None,'source_url':VYRO_DISCOVER,'stale':True,'error':message}

    def listing(self,force=False,source='all'):
        flags=third_party_campaign_flags()
        enabled_sources=[s for s in ('content_rewards','vyro') if flags.get(s)]
        src=str(source or 'all').strip().lower()
        if src=='content_rewards':
            if not flags['content_rewards']:
                return {
                    'data':[],'checked_at':None,'source_url':DISCOVER,'stale':False,'error':None,
                    'counts':{'all':0,'content_rewards':0,'vyro':0},
                    'sources':[],'enabled_sources':enabled_sources,
                    'third_party_campaigns_enabled':bool(enabled_sources),'source_errors':{},
                }
            cr=self.listing_cr(force=force)
            data=sort_campaigns_newest([c for c in (cr.get('data') or []) if not has_zero_budget_left(c)])
            return {
                **cr,
                'data':data,
                'counts':{'all':len(data),'content_rewards':len(data),'vyro':0},
                'sources':['content_rewards'],
                'enabled_sources':enabled_sources,
                'third_party_campaigns_enabled':bool(enabled_sources),
                'source_errors':{'content_rewards':cr['error']} if cr.get('error') else {},
            }
        if src=='vyro':
            if not flags['vyro']:
                return {
                    'data':[],'checked_at':None,'source_url':VYRO_DISCOVER,'stale':False,'error':None,
                    'counts':{'all':0,'content_rewards':0,'vyro':0},
                    'sources':[],'enabled_sources':enabled_sources,
                    'third_party_campaigns_enabled':bool(enabled_sources),'source_errors':{},
                }
            vy=self.listing_vyro(force=force)
            data=sort_campaigns_newest([c for c in (vy.get('data') or []) if not has_zero_budget_left(c)])
            return {
                **vy,
                'data':data,
                'counts':{'all':len(data),'content_rewards':0,'vyro':len(data)},
                'sources':['vyro'],
                'enabled_sources':enabled_sources,
                'third_party_campaigns_enabled':bool(enabled_sources),
                'source_errors':{'vyro':vy['error']} if vy.get('error') else {},
            }
        if not enabled_sources:
            return {
                'data':[],'checked_at':None,'source_url':DISCOVER,'stale':False,'error':None,
                'source_errors':{},'sources':[],'enabled_sources':[],
                'third_party_campaigns_enabled':False,
                'counts':{'all':0,'content_rewards':0,'vyro':0},
            }
        cr={'data':[],'checked_at':None,'stale':False,'error':None}
        vy={'data':[],'checked_at':None,'stale':False,'error':None}
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_cr=pool.submit(self.listing_cr,force) if flags['content_rewards'] else None
            f_vy=pool.submit(self.listing_vyro,force) if flags['vyro'] else None
            if f_cr is not None:cr=f_cr.result()
            if f_vy is not None:vy=f_vy.result()
        cr_items=[c for c in (cr.get('data') or []) if not has_zero_budget_left(c)]
        vy_items=[c for c in (vy.get('data') or []) if not has_zero_budget_left(c)]
        combined=sort_campaigns_newest(cr_items+vy_items)
        source_errors={}
        if cr.get('error'):source_errors['content_rewards']=cr['error']
        if vy.get('error'):source_errors['vyro']=vy['error']
        checked_candidates=[t for t in (cr.get('checked_at'),vy.get('checked_at')) if t]
        # Only raise top-level error if ALL enabled sources failed or the combined list is empty; partial errors stay in source_errors.
        top_error=' '.join(source_errors.values()) if (source_errors and (not combined or len(source_errors)==len(enabled_sources))) else None
        return {
            'data':combined,
            'checked_at':max(checked_candidates) if checked_candidates else None,
            'source_url':DISCOVER,
            'stale':bool(cr.get('stale') or vy.get('stale')),
            'error':top_error,
            'source_errors':source_errors,
            'sources':enabled_sources,
            'enabled_sources':enabled_sources,
            'third_party_campaigns_enabled':bool(enabled_sources),
            'counts':{'all':len(combined),'content_rewards':len(cr_items),'vyro':len(vy_items)},
        }

    def detail(self,id):
        if not ID.fullmatch(id):abort(404)
        flags=third_party_campaign_flags()
        if is_vyro_id(id):
            if not flags['vyro']:abort(404)
            slug=vyro_slug(id)
            cached=self.cached('detail:'+id)
            if not cached:
                # Refresh Vyro listing first so we get full structured requirements & media links
                self.listing_vyro(force=False)
                cached=self.cached('detail:'+id)
            if cached and cached.get('data'):
                result={**cached,'stale':False,'error':None}
            else:
                result=self.read('detail:'+id,VYRO_BASE+'/campaigns/'+slug,lambda h:parse_vyro_detail_page(h,slug),3600,site_label='Vyro')
                if not result.get('data'):abort(404)
            result['saved_instructions']=self.saved_instructions(id)
            return result
        if not flags['content_rewards']:abort(404)
        listing=self.cached('listing') or self.listing_cr()
        in_listing = bool(listing and id in {c['id'] for c in (listing.get('data') or [])})
        has_saved = bool(self.cached('detail:'+id) or self.saved_instructions(id).get('saved_at'))
        if not in_listing and not has_saved:
            # Allow direct fetch for valid campaign UUIDs that rotated off page 1
            result=self.read('detail:'+id,BASE+'/c/campaigns/'+id,parse_detail,3600)
            if not result.get('data'):abort(404)
        else:
            result=self.read('detail:'+id,BASE+'/c/campaigns/'+id,parse_detail,3600)
        # Derive for existing snapshots too, preserving their original checked_at.
        if result.get('data'):
            result['data']['instructions']=public_instructions(result['data'].get('public_details',[]),result['data'].get('description',''))
            result['data'].setdefault('source','content_rewards')
            result['data'].setdefault('source_label','Content Rewards')
        result['saved_instructions']=self.saved_instructions(id)
        return result

    def saved_instructions(self,id):
        with self.store.connect() as db:r=db.execute('SELECT body FROM campaign_instructions WHERE id=?',(id,)).fetchone()
        return json.loads(r['body']) if r else {'text':'','saved_at':None}

    def save_instructions(self,id,text,complete=False,source_urls=None):
        if not ID.fullmatch(id):abort(404)
        if is_vyro_id(id):
            det=self.detail(id)
            if not det.get('data'):abort(404)
            site_name='Vyro'
        else:
            site_name='Content Rewards'
            listing=self.cached('listing') or self.listing_cr()
            in_listing = bool(listing and id in {c['id'] for c in (listing.get('data') or [])})
            has_cached = bool(self.cached('detail:'+id) or self.saved_instructions(id).get('saved_at'))
            if not in_listing and not has_cached:
                det = self.read('detail:'+id,BASE+'/c/campaigns/'+id,parse_detail,3600)
                if not det.get('data'):abort(404)
        if not isinstance(text,str) or len(text)>200000:abort(400,description='Instructions must be text of at most 200,000 characters; nothing is truncated.')
        if type(complete) is not bool:abort(400)
        source_urls=source_urls or []
        from urllib.parse import urlsplit
        if not isinstance(source_urls,list) or len(source_urls)>30 or any(not isinstance(u,str) or len(u)>2000 or urlsplit(u).scheme!='https' or not urlsplit(u).hostname or urlsplit(u).username or urlsplit(u).password for u in source_urls):abort(400,description='Use HTTPS source document links.')
        if complete and not text.strip():abort(400,description='Read and save the complete rules before marking them complete.')
        body={'text':text.strip(),'saved_at':datetime.now(timezone.utc).isoformat(),'source':f'Owner-pasted instructions; not verified against {site_name}','complete':complete,'source_urls':source_urls}
        with self.store.connect() as db:
            old=db.execute('SELECT body FROM campaign_instructions WHERE id=?',(id,)).fetchone()
            if old:db.execute('INSERT INTO campaign_instruction_history VALUES (?,?,?)',(id,body['saved_at'],old['body']))
            db.execute('INSERT OR REPLACE INTO campaign_instructions VALUES (?,?)',(id,json.dumps(body)))
        return body


def install_campaigns(app,store,vault=None,drive_sync=None):
    from campaign_alerts import CampaignAlertMonitor
    directory=CampaignDirectory(store);app.config['CAMPAIGNS']=directory
    monitor=CampaignAlertMonitor(store,vault,directory,drive_sync=drive_sync,logger=app.logger)
    app.config['CAMPAIGN_ALERTS']=monitor
    app.extensions['run_campaign_alerts']=monitor.poll_if_due

    @app.get('/campaigns')
    def campaigns_page():return send_file(Path(__file__).parent/'static'/'index.html')

    def _enrich_listing(res):
        from campaign_scout import parse_campaign_financials
        enriched = []
        for item in (res.get('data') or []):
            row = dict(item)
            row.update(parse_campaign_financials(row))
            enriched.append(row)
        out = dict(res)
        out['data'] = enriched
        return out

    @app.get('/api/campaigns')
    def campaigns_listing():
        src = (request.args.get('source') or 'all').strip().lower()
        if src not in ('all', 'content_rewards', 'vyro'):
            src = 'all'
        res = directory.listing(force=False, source=src)
        return jsonify(_enrich_listing(res))

    @app.post('/api/campaigns/refresh')
    def campaigns_refresh():
        body = request.get_json(silent=True) or {}
        src = str(request.args.get('source') or body.get('source') or 'all').strip().lower()
        if src not in ('all', 'content_rewards', 'vyro'):
            src = 'all'
        res = directory.listing(force=True, source=src)
        if src == 'all' and not res.get('stale'):
            try:
                monitor.process_listing(res, send_alerts=True)
            except Exception:
                app.logger.exception('Campaign alert check on refresh failed')
        return jsonify(_enrich_listing(res))

    @app.get('/api/campaigns/alerts')
    def campaigns_alerts_get():
        return jsonify(monitor.get_state())

    @app.post('/api/campaigns/alerts')
    def campaigns_alerts_save():
        body = request.get_json(silent=True) or {}
        return jsonify(ok=True, **monitor.save_config(body))

    @app.post('/api/campaigns/alerts/register-push')
    def campaigns_alerts_register_push():
        body = request.get_json(silent=True) or {}
        state = monitor.register_push_token(
            token=body.get('token', ''),
            platform=body.get('platform', 'ios'),
            device_name=body.get('device_name', ''),
        )
        return jsonify(ok=True, **state)

    @app.post('/api/campaigns/alerts/unregister-push')
    def campaigns_alerts_unregister_push():
        body = request.get_json(silent=True) or {}
        state = monitor.unregister_push_token(token=body.get('token', ''))
        return jsonify(ok=True, **state)

    @app.post('/api/campaigns/alerts/check')
    def campaigns_alerts_check():
        result = monitor.check_now(force_refresh=True)
        return jsonify(**result, state=monitor.get_state())

    @app.post('/api/campaigns/alerts/test')
    def campaigns_alerts_test():
        return jsonify(monitor.send_test_alert())

    @app.post('/api/campaigns/alerts/read')
    def campaigns_alerts_read():
        return jsonify(ok=True, **monitor.mark_read())

    @app.get('/api/campaigns/<id>')
    def campaigns_detail(id):return jsonify(directory.detail(id))

    @app.get('/api/campaigns/<id>/files')
    def campaigns_files(id):
        from campaign_scout import crawl_campaign_files
        detail = directory.detail(id)
        return jsonify(files=crawl_campaign_files(detail), campaign_id=id)

    def _run_scout(query, from_campaign_title=False, extra_items=None):
        from campaign_scout import scout_campaign_content
        exclude_streamers = request.args.get('no_streamers', '1') != '0'
        platform = request.args.get('platform', 'all').strip() or 'all'
        sort = request.args.get('sort', 'relevant').strip() or 'relevant'
        try:
            limit = max(6, min(50, int(request.args.get('limit', '24'))))
        except (TypeError, ValueError):
            limit = 24
        items = scout_campaign_content(
            query,
            exclude_streamers=exclude_streamers,
            limit=limit,
            platform=platform,
            sort=sort,
            from_campaign_title=from_campaign_title,
        )
        if extra_items and platform in ('all', 'campaign_example'):
            seen_u = {it.get('url') for it in items}
            extras = [it for it in extra_items if it.get('url') and it['url'] not in seen_u]
            items = extras + items
        breakdown = {}
        for it in items:
            key = 'youtube_shorts' if (it.get('source') == 'youtube' and it.get('format') == 'short') else it.get('source', 'other')
            breakdown[key] = breakdown.get(key, 0) + 1
        return jsonify(
            query=query,
            platform=platform,
            sort=sort,
            exclude_streamers=exclude_streamers,
            total=len(items),
            sources_breakdown=breakdown,
            items=items,
        )

    @app.get('/api/scout')
    def standalone_scout():
        q = request.args.get('q', '').strip()
        if not q:
            raise ValueError('Enter a topic or search query to scout YouTube Shorts, TikTok, and YouTube.')
        return _run_scout(q, from_campaign_title=False)

    @app.get('/api/campaigns/<id>/scout')
    def campaigns_scout(id):
        from campaign_scout import crawl_campaign_files
        detail = directory.detail(id)
        title = (detail.get('data') or {}).get('title') or ''
        raw_q = request.args.get('q', '').strip()
        extra_examples = []
        try:
            for f in crawl_campaign_files(detail):
                if f.get('is_scout_example') or f.get('role') == 'scout_example':
                    extra_examples.append({
                        'title': f.get('label') or 'Campaign Example Short',
                        'url': f.get('url') or '',
                        'source': 'campaign_example',
                        'platform': 'Campaign Example',
                        'format': 'short',
                        'author': f.get('folder_name') or 'Frame.io Campaign Examples',
                        'views': 'Official Example',
                        'thumbnail': (detail.get('data') or {}).get('thumbnail_url') or '',
                        'importable': True,
                        'is_campaign_example': True,
                    })
        except Exception:
            extra_examples = []
        return _run_scout(raw_q or title, from_campaign_title=not bool(raw_q), extra_items=extra_examples)

    @app.post('/api/campaigns/<id>/instructions')
    def campaigns_instructions(id):
        from campaign_scout import crawl_campaign_files
        body=request.get_json(silent=True)
        if not isinstance(body,dict) or 'text' not in body:abort(400)
        saved=directory.save_instructions(id,body['text'],body.get('complete',False),body.get('source_urls'))
        out=dict(saved)
        out['files']=crawl_campaign_files(directory.detail(id))
        return jsonify(out)

    @app.post('/api/campaigns/<id>/import-brief')
    def campaign_import_brief(id):
        from campaign_documents import fetch_brief_url
        from campaign_scout import crawl_campaign_files
        body=request.get_json(silent=True) or {}
        raw_url=str(body.get('url') or '').strip()
        if not raw_url:
            raise ValueError('Paste a Google Doc, Google Drive, Notion, PDF, or webpage brief link.')
        replace=bool(body.get('replace',False))
        imported=fetch_brief_url(raw_url)
        old=directory.saved_instructions(id)
        old_text=(old.get('text') or '').strip()
        header=f"BRIEF ({imported['title']} · {imported['url']})"
        block=f"{header}\n{imported['text']}".strip()
        if replace or not old_text:
            combined=block
        elif imported['text'] in old_text:
            combined=old_text
        else:
            combined=f"{old_text}\n\n{block}"
        if len(combined)>200000:
            raise ValueError('Combined rules exceed 200,000 characters. Clear old rules or replace instead of appending.')
        urls=list(old.get('source_urls') or [])
        if imported['url'] not in urls and len(urls)<30:
            urls.append(imported['url'])
        saved=directory.save_instructions(id,combined,True,urls)
        files=crawl_campaign_files(directory.detail(id))
        return jsonify(
            ok=True,
            title=imported['title'],
            url=imported['url'],
            links_found=len(imported.get('links') or []),
            text=saved['text'],
            saved_at=saved['saved_at'],
            source_urls=saved.get('source_urls',[]),
            files=files,
        )

    @app.post('/api/campaigns/<id>/document')
    def campaign_document(id):
        from campaign_documents import extract
        from campaign_scout import crawl_campaign_files
        import uuid
        incoming=request.files.get('document')
        if not incoming:raise ValueError('Choose a TXT, Markdown or text PDF rules file.')
        fname=(request.headers.get('X-Filename') or incoming.filename or 'brief.txt').strip()
        payload=incoming.read(20*1024**2+1)
        text=extract(fname,payload)
        old=directory.saved_instructions(id)
        folder=store.directory/'campaign-documents'/id;folder.mkdir(parents=True,exist_ok=True)
        suffix=Path(fname).suffix.lower() or '.txt'
        path=folder/(uuid.uuid4().hex+suffix);path.write_bytes(payload)
        old_text=(old.get('text') or '').strip()
        block='DOCUMENT: '+fname+'\n'+text
        combined=(old_text+'\n\n'+block) if old_text else block
        saved=directory.save_instructions(id,combined,True,old.get('source_urls',[]))
        out=dict(saved)
        out['ok']=True
        out['files']=crawl_campaign_files(directory.detail(id))
        return jsonify(out)
