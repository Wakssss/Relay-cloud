'use strict';
const $=id=>document.getElementById(id);
let csrf='',overview={channels:[]},selected=null,detail=null,requestVersion=0,displayMode='graphs';
function el(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;}
function button(text,fn,cls='secondary'){const b=el('button',text,cls);b.type='button';b.addEventListener('click',fn);return b;}
const formatted=v=>v===null||v===undefined?'—':Number(v).toLocaleString();
const compact=v=>{const n=Number(v);if(!Number.isFinite(n))return '0';if(n<1000)return String(Math.round(n));return new Intl.NumberFormat('en',{notation:'compact',maximumFractionDigits:1}).format(n);};
const date=v=>v?new Date(v).toLocaleString('en-ZA',{timeZone:'Africa/Johannesburg'})+' SAST':'Not collected';
const shortDate=v=>v?new Date(v).toLocaleDateString('en-ZA',{timeZone:'Africa/Johannesburg',month:'short',day:'numeric',year:'numeric'}):'';
const axisDate=v=>{const d=new Date(v);return d.toLocaleString('en-ZA',{timeZone:'Africa/Johannesburg',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});};
async function api(path,options={}){const r=await fetch(path,{...options,headers:{...options.headers,...(options.method?{'X-CSRF-Token':csrf}:{})}});const data=await r.json();if(!r.ok)throw new Error(data.error||'Analytics request failed.');return data;}
const post=(path,body={})=>api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});

function niceCeiling(maxVal){
  if(!Number.isFinite(maxVal)||maxVal<=0)return 4;
  if(maxVal<=4)return 4;
  if(maxVal<=8)return 8;
  const rawStep=maxVal/4;
  const mag=Math.pow(10,Math.floor(Math.log10(rawStep)));
  const norm=rawStep/mag;
  const niceStep=(norm<=1?1:norm<=2?2:norm<=2.5?2.5:norm<=5?5:10)*mag;
  return Math.ceil(maxVal/niceStep)*niceStep;
}

function buildVideoLineSvg(series,metricLabel,uid){
  const ns='http://www.w3.org/2000/svg';
  const pts=(series&&Array.isArray(series.points))?series.points.filter(p=>p.value!==null&&p.value!==undefined):[];
  if(!pts.length){
    const msg=el('p','No '+metricLabel.toLowerCase()+' counts collected yet for this video.','hint');
    msg.style.padding='18px 10px';msg.style.margin='0';
    return msg;
  }
  const W=640,H=205,L=62,R=26,T=22,B=34,PW=W-L-R,PH=H-T-B;
  const svg=document.createElementNS(ns,'svg');
  svg.setAttribute('viewBox',`0 0 ${W} ${H}`);
  svg.setAttribute('role','img');
  const maxVal=Math.max(0,...pts.map(p=>Number(p.value)||0));
  const curVal=Number(pts[pts.length-1].value)||0;
  svg.setAttribute('aria-label',`${metricLabel} line graph starting from 0 up to ${curVal.toLocaleString()}`);

  const add=(parent,tag,attrs,text)=>{const e=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);if(text!==undefined)e.textContent=text;parent.append(e);return e;};

  // Gradient fill under the growth curve
  const defs=add(svg,'defs',{});
  const gradId='vg-'+String(uid).replace(/[^a-zA-Z0-9_-]/g,'');
  const grad=add(defs,'linearGradient',{id:gradId,x1:'0',y1:'0',x2:'0',y2:'1'});
  add(grad,'stop',{offset:'0%','stop-color':'#b9ed80','stop-opacity':'0.34'});
  add(grad,'stop',{offset:'100%','stop-color':'#b9ed80','stop-opacity':'0.02'});

  const top=niceCeiling(maxVal);
  const yOf=v=>T+PH-(Math.max(0,Number(v)||0)/top)*PH;

  // Smart X mapping: true time axis for recent videos, split-scale for archive videos (>30 days gap) so recent climb stays visible.
  const times=pts.map(p=>Date.parse(p.time));
  let xs=[];
  let splitArchive=false;
  if(pts.length===1){
    xs=[L+PW/2];
  }else if(pts.length>=2&&pts[0].origin&&(times[1]-times[0])>30*86400000){
    splitArchive=true;
    const tStart=times[1],tEnd=times[times.length-1];
    xs=pts.map((p,i)=>{
      if(i===0)return L;
      if(pts.length===2||tEnd===tStart)return L+PW;
      return L+PW*0.24+((times[i]-tStart)/(tEnd-tStart))*(PW*0.76);
    });
  }else{
    const lo=times[0],hi=times[times.length-1];
    xs=times.map((t,i)=>hi===lo?L+(i/Math.max(1,pts.length-1))*PW:L+((t-lo)/(hi-lo))*PW);
  }

  // Horizontal gridlines + Y-axis labels starting strictly at 0
  for(let i=0;i<=4;i++){
    const v=top*i/4;
    const y=yOf(v);
    add(svg,'line',{x1:L,x2:L+PW,y1:y,y2:y,stroke:i===0?'#526450':'#263426','stroke-width':i===0?'1.4':'1','stroke-dasharray':i===0?'':'4 4'});
    add(svg,'text',{x:L-10,y:y+4,'text-anchor':'end',fill:i===0?'#b9ed80':'#b8c7b3','font-size':'12','font-weight':i===0?'700':'600'},i===0?'0':compact(v));
  }

  // Area polygon under the line down to 0
  if(pts.length>=2){
    const lineCoords=pts.map((p,i)=>`${xs[i].toFixed(1)},${yOf(p.value).toFixed(1)}`);
    const areaCoords=[`${xs[0].toFixed(1)},${yOf(0).toFixed(1)}`,...lineCoords,`${xs[pts.length-1].toFixed(1)},${yOf(0).toFixed(1)}`];
    add(svg,'polygon',{points:areaCoords.join(' '),fill:`url(#${gradId})`});
    if(splitArchive){
      // Dashed rise from publish origin (0) to first Relay observation, solid line across live observations.
      add(svg,'line',{x1:xs[0].toFixed(1),y1:yOf(pts[0].value).toFixed(1),x2:xs[1].toFixed(1),y2:yOf(pts[1].value).toFixed(1),stroke:'#b9ed80','stroke-width':'2.4','stroke-dasharray':'5 4','stroke-opacity':'0.85'});
      if(pts.length>=3){
        add(svg,'polyline',{points:lineCoords.slice(1).join(' '),fill:'none',stroke:'#b9ed80','stroke-width':'3','stroke-linecap':'round','stroke-linejoin':'round'});
      }
    }else{
      add(svg,'polyline',{points:lineCoords.join(' '),fill:'none',stroke:'#b9ed80','stroke-width':'3','stroke-linecap':'round','stroke-linejoin':'round'});
    }
  }

  // Interactive data point markers (origin 0 + every real observation)
  const lastIdx=pts.length-1;
  pts.forEach((p,i)=>{
    const cx=xs[i],cy=yOf(p.value);
    const isOrigin=!!p.origin;
    const isLast=i===lastIdx;
    const tipText=(isOrigin?(p.label||'Published')+' ('+shortDate(p.time)+')':axisDate(p.time)+' SAST')+' · '+Number(p.value).toLocaleString()+' '+metricLabel.toLowerCase();
    if(isLast){
      add(svg,'circle',{cx:cx.toFixed(1),cy:cy.toFixed(1),r:'8',fill:'#b9ed80','fill-opacity':'0.22'});
    }
    const dot=add(svg,'circle',{
      cx:cx.toFixed(1),
      cy:cy.toFixed(1),
      r:isLast?'4.8':(isOrigin?'4':(pts.length>45?'2.2':'3.2')),
      fill:isOrigin?'#101710':'#b9ed80',
      stroke:isOrigin?'#b9ed80':'#0c120c',
      'stroke-width':isOrigin?'2':'1.2',
      tabindex:'0'
    });
    dot.setAttribute('aria-label',tipText);
    const tip=document.createElementNS(ns,'title');tip.textContent=tipText;dot.append(tip);
  });

  // Value callout near the final endpoint
  const endX=xs[lastIdx],endY=yOf(curVal);
  const labelText=compact(curVal);
  const lx=Math.min(L+PW-4,Math.max(L+28,endX-6));
  const ly=endY<T+24?endY+18:endY-10;
  add(svg,'text',{x:lx.toFixed(1),y:ly.toFixed(1),'text-anchor':'end',fill:'#f3faee','font-size':'12','font-weight':'700'},labelText);

  // X-axis date labels (origin -> latest)
  const leftLabel=(pts[0].label||'Published')+(pts[0].time?' · '+shortDate(pts[0].time):'');
  add(svg,'text',{x:L,y:H-10,'text-anchor':'start',fill:'#9eb09a','font-size':'11','font-weight':'600'},leftLabel);
  if(pts.length>=3){
    const mid=pts[Math.floor(pts.length/2)];
    add(svg,'text',{x:(L+PW/2).toFixed(1),y:H-10,'text-anchor':'middle',fill:'#7f917c','font-size':'11'},axisDate(mid.time));
  }
  add(svg,'text',{x:L+PW,y:H-10,'text-anchor':'end',fill:'#dce8d5','font-size':'11','font-weight':'600'},'Latest · '+axisDate(pts[lastIdx].time));

  return svg;
}

function setDisplayMode(mode){
  displayMode=mode;
  $('view-graphs').setAttribute('aria-pressed',String(mode==='graphs'));
  $('view-table').setAttribute('aria-pressed',String(mode==='table'));
  $('auto-video-graphs').hidden=mode!=='graphs';
  $('auto-table-wrap').hidden=mode!=='table';
}

async function load(){const version=++requestVersion;try{const state=await api('/api/state');csrf=state.csrf;const next=await api('/api/automatic-analytics');if(version!==requestVersion)return;overview=next;if(!overview.channels.some(c=>c.key===selected))selected=overview.channels[0]?.key;renderChannels();if(selected){const channel=await api('/api/automatic-analytics/channels/'+encodeURIComponent(selected));if(version!==requestVersion)return;detail=channel;renderDetail();}}catch(e){$('automatic-error').textContent=e.message;}}
function renderChannels(){
  $('automatic-schedule').textContent=overview.schedule;$('auto-count').textContent=overview.channels.length;$('auto-scope').textContent=overview.scope;
  $('collect-all').disabled=overview.running;$('collect-all').textContent=overview.running?'Collecting…':'Collect enabled channels';
  const list=$('auto-channels');list.replaceChildren();
  for(const c of overview.channels){const b=button('',()=>{selected=c.key;detail=null;$('auto-videos').replaceChildren();$('auto-video-graphs').replaceChildren();$('auto-detail').hidden=true;load();},'source-option'+(c.key===selected?' selected':''));b.append(el('strong',c.name),el('small',c.platform+' · '+(c.enabled?'Automatic on':'Paused')),el('small',c.watch_authorized?'Analytics connection saved':'Extra watch-time permission needed'));list.append(b);}
  $('auto-detail').hidden=!selected;
}
function sortedVideos(){
  const mode=$('graph-sort')?.value||'newest';
  const list=[...(detail?.videos||[])];
  if(mode==='views-desc')return list.sort((a,b)=>(Number(b.metrics?.views)||0)-(Number(a.metrics?.views)||0));
  if(mode==='views-asc')return list.sort((a,b)=>(Number(a.metrics?.views)||0)-(Number(b.metrics?.views)||0));
  return list.sort((a,b)=>String(b.published_at||'').localeCompare(String(a.published_at||'')));
}
function renderVideoGraphs(){
  if(!detail)return;
  const c=detail.channel;
  const metricKey=$('graph-metric')?.value||'views';
  const metricLabel=metricKey==='likes'?'Likes':metricKey==='comments'?'Comments':'Views';
  const container=$('auto-video-graphs');
  container.replaceChildren();
  const vids=sortedVideos();
  for(const v of vids){
    const m=v.metrics||{};
    const series=(v.series&&v.series[metricKey])||{points:[]};
    const card=el('article',undefined,'video-graph-card');

    const head=el('div',undefined,'video-graph-head');
    const thumb=el('div',undefined,'video-graph-thumb');
    const placeholder=()=>thumb.replaceChildren(el('span','No thumb'));
    if(v.thumbnail_url?.startsWith('https://')){const img=el('img');img.src=v.thumbnail_url;img.alt='';img.loading='lazy';img.decoding='async';img.referrerPolicy='no-referrer';img.addEventListener('error',placeholder,{once:true});thumb.append(img);}else placeholder();

    const meta=el('div',undefined,'video-graph-meta');
    let titleNode=el('span',v.title||v.id,'video-graph-title');
    if(v.url?.startsWith('https://')){titleNode=el('a',v.title||v.id,'video-graph-title');titleNode.href=v.url;titleNode.target='_blank';titleNode.rel='noopener noreferrer';}
    const pubText=v.published_at?'Published '+shortDate(v.published_at):'ID: '+v.id;
    const obsCount=series.observations||0;
    meta.append(titleNode,el('span',`${pubText} · ${obsCount} check${obsCount===1?'':'s'}`,'video-graph-sub'));

    const kpi=el('div',undefined,'video-graph-kpi');
    const currentVal=m[metricKey];
    kpi.append(el('strong',formatted(currentVal)),el('small',metricLabel));
    head.append(thumb,meta,kpi);

    const chartWrap=el('div',undefined,'video-graph-svg-wrap');
    chartWrap.append(buildVideoLineSvg(series,metricLabel,c.key+'-'+v.id+'-'+metricKey));

    const foot=el('div',undefined,'video-graph-foot');
    const pills=el('div',undefined,'video-graph-pills');
    pills.append(
      el('span','Views: '+formatted(m.views),'video-graph-pill'),
      el('span','Likes: '+formatted(m.likes),'video-graph-pill'),
      el('span','Comments: '+formatted(m.comments),'video-graph-pill')
    );
    if(m.average_watch_seconds!==null&&m.average_watch_seconds!==undefined){
      pills.append(el('span','Avg watch: '+Number(m.average_watch_seconds).toFixed(1)+'s','video-graph-pill'));
    }
    const histBtn=button('History',()=>showHistory(c.key,v));
    foot.append(pills,histBtn);

    card.append(head,chartWrap,foot);
    container.append(card);
  }
}
function renderDetail(){if(!detail)return;const c=detail.channel;window.analyticsChart?.setContext({url:'/api/automatic-analytics/channels/'+encodeURIComponent(c.key)+'/chart',name:c.name+' · '+c.platform,videos:detail.videos});
  $('auto-platform').textContent=c.platform+' · '+c.account_id;$('auto-name').textContent=c.name;$('auto-enabled').checked=!!c.enabled;
  $('auto-channel-status').textContent='Last successful collection: '+date(c.last_success)+(c.phase==='Collecting'?' · Collecting now…':'');
  $('auto-channel-error').textContent=c.error||'';$('auto-channel-error').hidden=!c.error;
  $('collect-one').disabled=overview.running;$('collect-one').textContent=c.enabled?'Collect this channel':'Paused — enable to collect';$('collect-one').disabled=overview.running||!c.enabled;
  const notes=$('auto-notes');notes.replaceChildren(...(c.notes||[]).map(n=>el('p',n)));
  $('auto-empty').hidden=!!detail.videos.length;
  renderVideoGraphs();
  const rows=$('auto-videos');rows.replaceChildren();
  for(const v of sortedVideos()){
    const tr=el('tr'),title=el('td');let name=el('span',v.title||v.id);
    if(v.url?.startsWith('https://')){name=el('a',v.title||v.id);name.href=v.url;name.target='_blank';name.rel='noopener noreferrer';}
    const thumb=el('div',undefined,'auto-thumbnail');
    const placeholder=()=>thumb.replaceChildren(el('span','Thumbnail unavailable'));
    if(v.thumbnail_url?.startsWith('https://')){const img=el('img');img.src=v.thumbnail_url;img.alt='Thumbnail for '+(v.title||v.id);img.loading='lazy';img.decoding='async';img.referrerPolicy='no-referrer';img.addEventListener('error',placeholder,{once:true});thumb.append(img);}else placeholder();
    title.append(name,thumb,el('small',v.id));tr.append(title);
    const m=v.metrics||{};for(const key of ['views','likes','comments'])tr.append(el('td',formatted(m[key])));
    tr.append(el('td',m.average_watch_seconds===null||m.average_watch_seconds===undefined?'—':Number(m.average_watch_seconds).toFixed(2)+' s'));
    const scope=el('td',m.watch_scope||'Counts only; watch time unavailable');scope.append(el('small','Counts observed: '+date(v.updated_at)));
    if(m.watch_updated_at)scope.append(el('small','Watch report observed: '+date(m.watch_updated_at)));
    if(m.report_start)scope.append(el('small',m.report_start+' → '+m.report_end_requested+' (provider calendar dates)'));
    tr.append(scope);const history=el('td');history.append(button('View',()=>showHistory(c.key,v)));tr.append(history);rows.append(tr);
  }
  setDisplayMode(displayMode);
}
async function showHistory(key,video){try{const result=await api('/api/automatic-analytics/channels/'+encodeURIComponent(key)+'/videos/'+encodeURIComponent(video.id)+'/history');$('history-title').textContent=detail.channel.name+' · '+video.title;const chartBox=$('history-chart');chartBox.replaceChildren();if(video.series?.views)chartBox.append(buildVideoLineSvg(video.series.views,'Views','modal-'+video.id));const history=$('auto-history');history.replaceChildren(...result.history.map(r=>{const m=r.metrics||{};return el('p',date(r.updated_at)+' · '+formatted(m.views)+' views · '+formatted(m.likes)+' likes · '+(m.average_watch_seconds==null?'watch time unavailable':Number(m.average_watch_seconds).toFixed(2)+' s average watch')+'\n'+(m.watch_scope||'Counts snapshot'));}));$('history-dialog').showModal();}catch(e){$('automatic-error').textContent=e.message;}}
$('close-history').addEventListener('click',()=>$('history-dialog').close());
$('view-graphs').addEventListener('click',()=>setDisplayMode('graphs'));
$('view-table').addEventListener('click',()=>setDisplayMode('table'));
$('graph-metric').addEventListener('change',renderVideoGraphs);
$('graph-sort').addEventListener('change',renderDetail);
$('auto-enabled').addEventListener('change',async()=>{try{await post('/api/automatic-analytics/channels/'+encodeURIComponent(selected),{enabled:$('auto-enabled').checked});await load();}catch(e){$('automatic-error').textContent=e.message;}});
for(const [id,body] of [['collect-all',()=>({})],['collect-one',()=>({channel:selected})]])$(id).addEventListener('click',async()=>{try{$(id).disabled=true;$('automatic-error').textContent='';await post('/api/automatic-analytics/collect',body());await load();}catch(e){$('automatic-error').textContent=e.message;}});
for(const platform of ['youtube','instagram'])$('add-'+platform).addEventListener('click',async()=>{try{if(platform==='instagram'&&location.hostname==='127.0.0.1'){const target=new URL(location.href);target.hostname='localhost';target.searchParams.set('authorize','instagram');location.assign(target);return;}const result=await post('/api/automatic-analytics/connect/'+platform);location.assign(result.url);}catch(e){$('automatic-error').textContent=e.message;}});
$('meta-callback').textContent=location.origin+'/auth/automatic-analytics/instagram/callback';
load().then(()=>{const url=new URL(location.href);if(url.searchParams.get('authorize')==='instagram'){url.searchParams.delete('authorize');history.replaceState(null,'',url);$('add-instagram').click();}});
setInterval(()=>{if(!document.hidden&&overview.running&&!$('history-dialog').open)load();},2500);
