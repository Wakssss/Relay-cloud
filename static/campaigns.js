'use strict';
const $=id=>document.getElementById(id);
let snapshot={data:[]},csrf='',requestId=0,activeSort='default';
const el=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;};
const date=value=>value?new Date(value).toLocaleString('en-ZA',{timeZone:'Africa/Johannesburg'})+' SAST':'Not yet checked';
function parseMoney(str){
  if(!str)return null;
  const m=String(str).replace(/,/g,'').match(/\$([\d.]+)\s*([kKmM])?/);
  if(!m)return null;
  let v=parseFloat(m[1]);
  if(!Number.isFinite(v))return null;
  const unit=(m[2]||'').toLowerCase();
  if(unit==='k')v*=1000;
  else if(unit==='m')v*=1000000;
  return v;
}
function parsePayPer1k(rate){
  if(!rate||!/\/\s*1k/i.test(rate))return null;
  const cleaned=String(rate).replace(/,/g,'').replace(/\/\s*1k\b/gi,'');
  const matches=[...cleaned.matchAll(/\$?([\d.]+)\s*([kKmM])?/g)];
  let best=null;
  for(const m of matches){
    let v=parseFloat(m[1]);
    if(!Number.isFinite(v))continue;
    const u=(m[2]||'').toLowerCase();
    if(u==='k')v*=1000;else if(u==='m')v*=1000000;
    if(best===null||v>best)best=v;
  }
  return best;
}
function parseAgeMinutes(age){
  if(!age)return null;
  const m=String(age).trim().toLowerCase().match(/^(\d+)\s*(mo|m|h|d|w|y)$/);
  if(!m)return null;
  const n=parseInt(m[1],10);
  const mult={m:1,h:60,d:1440,w:10080,mo:43200,y:525600}[m[2]];
  return mult?n*mult:null;
}
function parsePot(budget){
  if(!budget)return null;
  const parts=String(budget).split('/');
  if(parts.length!==2)return null;
  const paid=parseMoney(parts[0]),total=parseMoney(parts[1]);
  if(paid===null||total===null||total<=0)return null;
  return {paid,total,ratio:paid/total,remaining:Math.max(0,total-paid)};
}
function sourceLink(url,text){const a=el('a',text);a.href=url;a.target='_blank';a.rel='noopener noreferrer';return a;}
function thumbnail(url,title){
  const box=el('div',undefined,'campaign-thumbnail');
  const fallback=()=>box.replaceChildren(el('span','Thumbnail unavailable'));
  let safe=false;try{const u=new URL(url);safe=u.protocol==='https:'&&u.hostname==='crusercontent.com'&&!u.username&&!u.password&&(!u.port||u.port==='443');}catch(e){}
  if(safe){const img=el('img');img.src=url;img.alt='Thumbnail for '+title;img.loading='lazy';img.decoding='async';img.referrerPolicy='no-referrer';img.addEventListener('error',fallback,{once:true});box.append(img);}else fallback();
  return box;
}
async function api(path,options={}){const r=await fetch(path,options);const value=await r.json();if(!r.ok)throw new Error(value.error||'Campaign information could not be loaded.');return value;}
function render(){
  const q=$('campaign-search').value.toLowerCase(),platform=$('campaign-platform').value;
  let campaigns=snapshot.data.filter(c=>(!platform||c.platforms.includes(platform))&&(!q||(c.title+' '+c.organizer).toLowerCase().includes(q)));
  if(activeSort==='newest'){
    campaigns=[...campaigns].sort((a,b)=>{
      const aa=parseAgeMinutes(a.listed_age),bb=parseAgeMinutes(b.listed_age);
      if(aa===null&&bb===null)return 0;
      if(aa===null)return 1;
      if(bb===null)return -1;
      return aa-bb;
    });
  }else if(activeSort==='highest_pay'){
    campaigns=[...campaigns].sort((a,b)=>{
      const pa=parsePayPer1k(a.rate),pb=parsePayPer1k(b.rate);
      if(pa===null&&pb===null)return 0;
      if(pa===null)return 1;
      if(pb===null)return -1;
      return pb-pa;
    });
  }else if(activeSort==='least_filled'){
    campaigns=campaigns.filter(c=>{const p=parsePot(c.budget_display);return p&&p.ratio<1;}).sort((a,b)=>{
      const pa=parsePot(a.budget_display),pb=parsePot(b.budget_display);
      if(pa.ratio!==pb.ratio)return pa.ratio-pb.ratio;
      return pb.remaining-pa.remaining;
    });
  }
  $('campaign-freshness').textContent=`${campaigns.length} shown of ${snapshot.data.length} public listings · Checked ${date(snapshot.checked_at)}${snapshot.stale?' · Saved snapshot; availability needs checking':''}. The directory may contain more campaigns.`;
  $('campaign-error').textContent=snapshot.error||'';
  const list=$('campaign-list');list.replaceChildren();$('campaign-empty').hidden=campaigns.length>0;
  for(const c of campaigns){
    const card=el('article',undefined,'campaign-card');card.append(thumbnail(c.thumbnail_url,c.title),el('span',c.organizer,'eyebrow'),el('h2',c.title),el('p',c.rate||'Rate not listed','rate'));
    card.append(el('p',c.platforms.join(' · ')||'Platforms not listed','hint'));
    if(c.budget_display){const pot=parsePot(c.budget_display);const pct=pot?` (${Math.round(pot.ratio*100)}% filled)`:'';card.append(el('p','Budget progress: '+c.budget_display+pct));}
    if(c.listed_age)card.append(el('small','Listed age: '+c.listed_age+' · not a deadline'));
    const actions=el('div',undefined,'card-actions'),b=el('button','View details','secondary');b.type='button';b.onclick=()=>details(c);actions.append(b,sourceLink(c.url,'Open campaign ↗'));card.append(actions);list.append(card);
  }
}
async function load(refresh=false){
  $('refresh-campaigns').disabled=true;
  try{snapshot=await api(refresh?'/api/campaigns/refresh':'/api/campaigns',refresh?{method:'POST',headers:{'X-CSRF-Token':csrf}}:{});render();}
  catch(e){$('campaign-error').textContent=e.message;}
  finally{$('refresh-campaigns').disabled=false;}
}
function instructions(c,result){
  const section=el('section',undefined,'campaign-instructions');
  section.append(el('h3','Rules and instructions'),el('p','Source wording from the public campaign page. This may not include every requirement.','hint'));
  for(const item of result.data?.instructions||[]){
    section.append(el('h4',item.heading));
    if(item.locked)section.append(el('p','Locked on Content Rewards. Join there to read this section.','hint'));
    else for(const line of item.lines)section.append(el('p',line));
  }
  if(!(result.data?.instructions||[]).length)section.append(el('p','No public instructions could be read. Check the original campaign.'));
  section.append(el('h4','Your saved campaign instructions'),el('p','After joining, paste the rules you can access below. Saved only for this campaign; owner-provided text is not verified against the source.','hint'));
  const input=el('textarea');input.rows=8;input.maxLength=200000;input.style.width='100%';input.setAttribute('aria-label','Campaign rules and instructions');input.placeholder='Paste campaign rules here, ideally one instruction per line.';input.value=result.saved_instructions?.text||'';
  const checklist=el('div'),status=el('p',result.saved_instructions?.saved_at?'Saved '+date(result.saved_instructions.saved_at):'No pasted instructions saved.','hint');status.setAttribute('aria-live','polite');
  const showChecklist=text=>{checklist.replaceChildren();if(!text.trim())return;checklist.append(el('p','Review checklist (one item per pasted line; wording preserved)','hint'));for(const line of text.split(/\r?\n/).map(s=>s.trim()).filter(Boolean)){const label=el('label'),check=el('input');check.type='checkbox';label.style.display='block';label.append(check,document.createTextNode(' '+line));checklist.append(label);}checklist.append(el('p','Checkmarks are for this review only. Saving rules does not verify a clip or approve publishing.','hint'));};
  showChecklist(input.value);
  const urls=el('textarea');urls.rows=2;urls.style.width='100%';urls.setAttribute('aria-label','Source document URLs');urls.placeholder='Source document HTTPS links, one per line (links are recorded; private pages are not automatically fetched).';urls.value=(result.saved_instructions?.source_urls||[]).join('\n');
  const complete=el('input');complete.type='checkbox';complete.checked=result.saved_instructions?.complete===true;const completeLabel=el('label');completeLabel.append(complete,document.createTextNode(' Complete brief: I have read/imported every rules and reference document, including linked pages. No locked or unreadable requirements remain.'));
  input.oninput=()=>{complete.checked=false;};urls.oninput=()=>{complete.checked=false;};
  const file=el('input');file.type='file';file.accept='.txt,.md,.pdf';file.setAttribute('aria-label','Import complete rules document');
  file.onchange=async()=>{if(!file.files[0])return;complete.checked=false;const data=new FormData();data.append('document',file.files[0]);try{const saved=await api('/api/campaigns/'+c.id+'/document',{method:'POST',headers:{'X-CSRF-Token':csrf},body:data});input.value=saved.text;showChecklist(saved.text);status.textContent='Full document imported. Review all text and linked requirements, then save the complete brief.';}catch(e){status.textContent=e.message;}finally{file.value='';}};
  section.append(el('p','Import every complete TXT/Markdown/text PDF rules file. Scanned or unreadable pages need a text/OCR copy. Earlier saved revisions and imported originals are retained.','hint'),file,urls,completeLabel);
  const save=el('button','Save instructions','secondary');save.type='button';save.onclick=async()=>{save.disabled=true;try{const saved=await api('/api/campaigns/'+c.id+'/instructions',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify({text:input.value,complete:complete.checked,source_urls:urls.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean)})});status.textContent='Saved '+date(saved.saved_at);showChecklist(saved.text);}catch(e){status.textContent=e.message;}finally{save.disabled=false;}};
  section.append(input,save,status,checklist);return section;
}
async function details(c){
  const id=++requestId,box=$('campaign-detail');$('campaign-detail-title').textContent=c.title;box.replaceChildren(el('p','Loading public details…'));$('campaign-dialog').showModal();
  try{
    const result=await api('/api/campaigns/'+c.id);if(id!==requestId)return;
    box.replaceChildren(sourceLink(c.url,'Open / join on Content Rewards ↗'),el('p','Details checked '+date(result.checked_at),'hint'));
    const studio=el('a','Use campaign in Clip Studio','secondary');studio.href='/studio?campaign='+encodeURIComponent(c.id);box.append(studio);
    if(result.error)box.append(el('p',result.error,'form-error'));
    const d=result.data;if(!d){box.append(instructions(c,result));return;}
    box.prepend(thumbnail(d.thumbnail_url||c.thumbnail_url,c.title));
    box.append(el('p',d.status||'Current acceptance status not available'),el('p',d.description));
    for(const payout of d.payouts){const p=el('div',undefined,'campaign-payout');p.append(el('strong',payout.platform));for(const [label,value] of Object.entries(payout.fields))p.append(el('p',label+': '+value));box.append(p);}
    if(d.requirements_locked)box.append(el('p','Requirements or reference files are locked until you join on Content Rewards. Review them there before editing or posting.','hint'));
    box.append(instructions(c,result));
    box.append(el('p','Deadline: not confirmed here. Check the campaign page.','hint'));
    const disclosure=el('details'),summary=el('summary','All public details');disclosure.append(summary,el('div',d.public_details.join('\n'),'campaign-public'));box.append(disclosure);
  }catch(e){if(id===requestId)box.replaceChildren(el('p',e.message,'form-error'),sourceLink(c.url,'Open original campaign ↗'));}
}
$('campaign-search').addEventListener('input',render);$('campaign-platform').addEventListener('change',render);
for(const tab of document.querySelectorAll('#campaign-sort-tabs .filter-tab')){
  tab.addEventListener('click',()=>{
    activeSort=tab.dataset.sort;
    for(const t of document.querySelectorAll('#campaign-sort-tabs .filter-tab'))t.classList.toggle('active',t===tab);
    render();
  });
}
$('refresh-campaigns').addEventListener('click',()=>load(true));$('close-campaign').onclick=()=>{requestId++;$('campaign-dialog').close();};
(async()=>{try{csrf=(await api('/api/state')).csrf;await load();}catch(e){$('campaign-error').textContent=e.message;}})();
