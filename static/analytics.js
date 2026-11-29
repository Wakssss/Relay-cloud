'use strict';
const $=id=>document.getElementById(id);
let platform='youtube',csrf='',data=null,loading=false,requestNumber=0;
const number=n=>n===null||n===undefined?'—':Number(n).toLocaleString();
function el(tag,text){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;return e;}
async function api(path,options={}){const response=await fetch(path,{...options,headers:{...options.headers,...(options.method?{'X-CSRF-Token':csrf}:{})}});const result=await response.json();if(!response.ok)throw new Error(result.error||'Could not load analytics.');return result;}
async function load(){const seq=++requestNumber,selected=platform;try{const state=await api('/api/state');csrf=state.csrf;const result=await api('/api/analytics/'+selected);if(seq!==requestNumber||selected!==platform)return;data=result;render();$('analytics-error').textContent='';}catch(e){if(seq===requestNumber)$('analytics-error').textContent=e.message;}}
function render(){
  if(!data)return;const account=data.account;window.analyticsChart?.setContext({url:'/api/analytics/'+platform+'/chart',name:(account.name||account.username||'Account')+' · '+platform,videos:data.videos});
  $('analytics-account').textContent=(platform==='youtube'?'YouTube · ':'Instagram · ')+(account.username?'@'+account.username:account.name||'Not connected');
  $('analytics-status').textContent=data.refreshing?'Refreshing…':data.connected?'Connected':'Connect account first';
  $('refresh-analytics').disabled=!data.connected||data.refreshing;
  $('analytics-scope').textContent=data.scope;$('analytics-limitations').textContent=data.limitations;
  $('metric-videos').textContent=data.videos.length;
  for(const metric of ['views','likes','comments']){const total=data.totals[metric];$('metric-'+metric).textContent=number(total.value);$('coverage-'+metric).textContent=total.covered?`${total.covered} of ${total.total} videos have figures`:'Unavailable / not fetched';}
  const rows=[...data.videos],sort=$('analytics-sort').value;
  rows.sort((a,b)=>sort==='recent'?String(b.submitted_at||'').localeCompare(String(a.submitted_at||'')):(b.metrics?.[sort]??-1)-(a.metrics?.[sort]??-1));
  $('analytics-empty').hidden=!!rows.length;const body=$('analytics-videos');body.replaceChildren();
  for(const row of rows){const tr=el('tr'),title=el('td');let link;
    if(row.url?.startsWith('https://')){link=el('a',row.title);link.href=row.url;link.target='_blank';link.rel='noopener noreferrer';}else link=el('span',row.title);
    title.append(link,el('small',row.video_id));
    if(row.error){const error=el('small',(row.updated_at?'Saved figures retained. ':'')+row.error);error.className='analytics-warning';title.append(error);}
    const status=row.metrics?.visibility||row.state;
    tr.append(title,el('td',status.replaceAll('_',' ')));
    for(const metric of ['views','likes','comments'])tr.append(el('td',number(row.metrics?.[metric])));
    const updated=el('td',row.updated_at?new Date(row.updated_at).toLocaleString('en-ZA',{timeZone:'Africa/Johannesburg'})+' SAST':'Not fetched');
    if(row.error)updated.append(el('small','Last attempt failed; figures may be stale.'));
    tr.append(updated);body.append(tr);
  }
}
for(const p of ['youtube','instagram'])$('tab-'+p).addEventListener('click',()=>{platform=p;data=null;window.analyticsChart?.clear();$('analytics-videos').replaceChildren();$('analytics-account').textContent='Loading account…';$('analytics-status').textContent='';$('metric-videos').textContent='—';$('refresh-analytics').disabled=true;for(const metric of ['views','likes','comments']){$('metric-'+metric).textContent='—';$('coverage-'+metric).textContent='Loading…';}$('analytics-scope').textContent='';$('analytics-limitations').textContent='';for(const other of ['youtube','instagram']){$('tab-'+other).className=other===p?'primary':'secondary';$('tab-'+other).setAttribute('aria-selected',String(other===p));}load();});
$('analytics-sort').addEventListener('change',render);
$('refresh-analytics').addEventListener('click',async()=>{const selected=platform;$('refresh-analytics').disabled=true;try{await api('/api/analytics/'+selected+'/refresh',{method:'POST'});await load();}catch(e){$('analytics-error').textContent=e.message;$('refresh-analytics').disabled=false;}});
load();
setInterval(()=>{if(!document.hidden&&data?.refreshing)load();},2000);
