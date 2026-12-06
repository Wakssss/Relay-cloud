"""Read-only Content Rewards public listings; no account or submission access."""
from datetime import datetime,timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit

import requests
from flask import abort,jsonify,send_file,request

BASE='https://contentrewards.com'
DISCOVER=BASE+'/c/discover/clipping'
ID=re.compile(r'^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$')


def thumbnail_url(value):
    if not isinstance(value,str):return None
    try:
        u=urlsplit(value)
        if u.scheme=='https' and u.hostname=='crusercontent.com' and not u.username and not u.password and u.port in (None,443):return value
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
            if path.startswith('/c/campaigns/') and ID.fullmatch(id):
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
        rate=re.search(r'\$[\d.,]+\s*(?:[–-]\s*\$?[\d.,]+\s*)?/\s*1[Kk]|\$[\d.,]+[KkMm]?\s+pool',raw)
        c['rate']=rate.group(0) if rate else None
        budget=re.search(r'(\$[\d.,]+[KkMm]?)\s*/\s*(\$[\d.,]+[KkMm]?)',raw)
        c['budget_display']=' / '.join(budget.groups()) if budget else None
        # Keep source wording and unknowns; no inferred earnings or deadline.
        c['listing_summary']=raw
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
            'deadline':None,'instructions':public_instructions(public,service.get('description',''))}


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


def fetch_public(url):
    # The caller constructs fixed-origin URLs from validated directory IDs.
    with requests.get(url,headers={'User-Agent':'Relay/8 (public campaign reader)'},timeout=(5,20),stream=True,allow_redirects=False) as r:
        r.raise_for_status()
        if r.status_code!=200 or 'text/html' not in r.headers.get('Content-Type',''):raise ValueError('Content Rewards did not return a public page.')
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

    def read(self,key,url,parser,ttl,force=False):
        with self.lock:
            old=self.cached(key);now=datetime.now(timezone.utc)
            age=(now-datetime.fromisoformat(old['checked_at'])).total_seconds() if old and old.get('schema')==2 else float('inf')
            if old and (age<60 or (not force and age<ttl)):return {**old,'stale':False,'error':None}
            try:
                result={'data':parser(self.fetch(url)),'checked_at':now.isoformat(),'source_url':url,'schema':2}
                with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO campaign_cache VALUES (?,?)',(key,json.dumps(result)))
                return {**result,'stale':False,'error':None}
            except Exception:
                message='Could not refresh Content Rewards. Check the original site; previously saved information may have changed.'
                if old:return {**old,'stale':True,'error':message}
                return {'data':[] if key=='listing' else None,'checked_at':None,'source_url':url,'stale':True,'error':message}

    def listing(self,force=False):return self.read('listing',DISCOVER,parse_listing,900,force)

    def detail(self,id):
        if not ID.fullmatch(id):abort(404)
        listing=self.cached('listing') or self.listing()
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
        result['saved_instructions']=self.saved_instructions(id)
        return result

    def saved_instructions(self,id):
        with self.store.connect() as db:r=db.execute('SELECT body FROM campaign_instructions WHERE id=?',(id,)).fetchone()
        return json.loads(r['body']) if r else {'text':'','saved_at':None}

    def save_instructions(self,id,text,complete=False,source_urls=None):
        if not ID.fullmatch(id):abort(404)
        listing=self.cached('listing') or self.listing()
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
        body={'text':text.strip(),'saved_at':datetime.now(timezone.utc).isoformat(),'source':'Owner-pasted instructions; not verified against Content Rewards','complete':complete,'source_urls':source_urls}
        with self.store.connect() as db:
            old=db.execute('SELECT body FROM campaign_instructions WHERE id=?',(id,)).fetchone()
            if old:db.execute('INSERT INTO campaign_instruction_history VALUES (?,?,?)',(id,body['saved_at'],old['body']))
            db.execute('INSERT OR REPLACE INTO campaign_instructions VALUES (?,?)',(id,json.dumps(body)))
        return body


def install_campaigns(app,store):
    directory=CampaignDirectory(store);app.config['CAMPAIGNS']=directory

    @app.get('/campaigns')
    def campaigns_page():return send_file(Path(__file__).parent/'static'/'campaigns.html')

    @app.get('/api/campaigns')
    def campaigns_listing():
        from campaign_scout import parse_campaign_financials
        res = directory.listing()
        enriched = []
        for item in (res.get('data') or []):
            row = dict(item)
            row.update(parse_campaign_financials(row))
            enriched.append(row)
        out = dict(res)
        out['data'] = enriched
        return jsonify(out)

    @app.post('/api/campaigns/refresh')
    def campaigns_refresh():
        from campaign_scout import parse_campaign_financials
        res = directory.listing(force=True)
        enriched = []
        for item in (res.get('data') or []):
            row = dict(item)
            row.update(parse_campaign_financials(row))
            enriched.append(row)
        out = dict(res)
        out['data'] = enriched
        return jsonify(out)

    @app.get('/api/campaigns/<id>')
    def campaigns_detail(id):return jsonify(directory.detail(id))

    @app.get('/api/campaigns/<id>/files')
    def campaigns_files(id):
        from campaign_scout import crawl_campaign_files
        detail = directory.detail(id)
        return jsonify(files=crawl_campaign_files(detail), campaign_id=id)

    def _run_scout(query, from_campaign_title=False):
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
        detail = directory.detail(id)
        title = (detail.get('data') or {}).get('title') or ''
        raw_q = request.args.get('q', '').strip()
        return _run_scout(raw_q or title, from_campaign_title=not bool(raw_q))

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
        old=directory.saved_instructions(id)
        # An unreadable new document must not leave the old brief marked complete.
        directory.save_instructions(id,old['text'],False,old.get('source_urls',[]))
        payload=incoming.read(20*1024**2+1)
        text=extract(incoming.filename,payload)
        folder=store.directory/'campaign-documents'/id;folder.mkdir(parents=True,exist_ok=True)
        path=folder/(uuid.uuid4().hex+Path(incoming.filename).suffix.lower());path.write_bytes(payload)
        old_text=(old.get('text') or '').strip()
        block='DOCUMENT: '+incoming.filename+'\n'+text
        combined=(old_text+'\n\n'+block) if old_text else block
        saved=directory.save_instructions(id,combined,True,old.get('source_urls',[]))
        out=dict(saved)
        out['ok']=True
        out['files']=crawl_campaign_files(directory.detail(id))
        return jsonify(out)
