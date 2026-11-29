'use strict';
(()=>{
 const make=(tag,text)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;return e;};
 const automatic=location.pathname==='/automatic-analytics',body=document.getElementById(automatic?'auto-videos':'analytics-videos');if(!body)return;
 const table=body.closest('.analytics-table-wrap')||body.closest('table').parentElement;
 const anchorTarget=automatic?(document.querySelector('.auto-toolbar')||table):table;
 const panel=make('section');panel.className='analytics-chart-panel';const tabs=make('div');tabs.className='card-actions';
 const tableButton=make('button',automatic?'Individual videos':'Table'),chartButton=make('button',automatic?'Channel / Cohort chart':'Line chart');for(const b of [tableButton,chartButton]){b.type='button';b.className='secondary';}tabs.append(tableButton,chartButton);
 const content=make('div');content.hidden=true;const controls=make('div');controls.className='chart-controls';
 function select(title,options){const label=make('label',title),input=make('select');input.setAttribute('aria-label',title);for(const [value,text] of options)input.add(new Option(text,value));label.append(input);controls.append(label);return input;}
 const scope=select('Collection',[['video','One video'],['week','Weekly publication collection'],['month','Monthly publication collection'],['all','All saved videos for this account']]);
 const video=select('Video',[]),metric=select('Metric',[['views','Views'],['likes','Likes'],['comments','Comments']]);
 const range=select('Observation history',[['7','Last 7 days'],['30','Last 30 days'],['90','Last 90 days'],['all','All saved history']]);range.value='30';
 const dateLabel=make('label','Collection date (SAST)'),anchor=make('input');anchor.type='date';anchor.setAttribute('aria-label','Collection date');const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'Africa/Johannesburg',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());const part=t=>parts.find(x=>x.type===t).value;anchor.value=part('year')+'-'+part('month')+'-'+part('day');dateLabel.append(anchor);controls.append(dateLabel);dateLabel.hidden=true;
 const title=make('h3','Observed counts over time'),status=make('p');status.className='hint';status.setAttribute('aria-live','polite');
 const plot=make('div');plot.className='analytics-line-plot';const note=make('p');note.className='hint';
 const dataDisclosure=make('details'),dataTable=make('div');dataDisclosure.append(make('summary','View plotted observations'),dataTable);
 content.append(controls,title,status,plot,note,dataDisclosure);panel.append(tabs,content);anchorTarget.before(panel);
 let context=null,version=0,signature='',isChart=false;
 function mode(chart){
  isChart=chart;
  if(automatic){
   const tb=document.querySelector('.auto-toolbar'),vg=document.getElementById('auto-video-graphs'),tw=document.getElementById('auto-table-wrap');
   if(tb)tb.hidden=chart;
   if(chart){if(vg)vg.hidden=true;if(tw)tw.hidden=true;}
   else{const isGraph=document.getElementById('view-graphs')?.getAttribute('aria-pressed')!=='false';if(vg)vg.hidden=!isGraph;if(tw)tw.hidden=isGraph;}
  }else{table.hidden=chart;}
  content.hidden=!chart;tableButton.setAttribute('aria-pressed',String(!chart));chartButton.setAttribute('aria-pressed',String(chart));if(chart)load();
 }
 tableButton.onclick=()=>mode(false);chartButton.onclick=()=>mode(true);mode(false);
 function clear(){context=null;signature='';version++;plot.replaceChildren();dataTable.replaceChildren();status.textContent='Loading account history…';}
 function setContext(next){
  const nextSignature=next.url+JSON.stringify(next.videos.map(v=>[v.id||v.video_id,v.title,v.updated_at]));if(signature===nextSignature)return;
  const old=context?.url===next.url?video.value:'';context=next;signature=nextSignature;version++;
  video.replaceChildren(...next.videos.map(v=>new Option(v.title||v.id||v.video_id,v.id||v.video_id)));
  if(next.videos.some(v=>(v.id||v.video_id)===old))video.value=old;
  if(isChart)load();
 }
 async function load(){
  video.parentElement.hidden=scope.value!=='video';dateLabel.hidden=!['week','month'].includes(scope.value);
  if(!context){status.textContent='Select an account with saved observations.';return;}
  const sequence=++version;plot.replaceChildren();dataTable.replaceChildren();status.textContent='Loading observed history…';note.textContent='';
  const query=new URLSearchParams({scope:scope.value,video:video.value,metric:metric.value,window:range.value,anchor:anchor.value,from_zero:scope.value==='video'?'1':'0'});
  try{
   const response=await fetch(context.url+'?'+query);const result=await response.json();if(sequence!==version)return;if(!response.ok)throw new Error(result.error||'Chart unavailable.');
   title.textContent=context.name+' · '+metric.selectedOptions[0].textContent+' · '+(scope.value==='video'?(video.selectedOptions[0]?.textContent||'No video'):scope.selectedOptions[0].textContent);
   note.textContent=result.measurement+(result.sampled?' The display samples long histories; saved observations are retained.':'');
   const valid=result.points.filter(p=>p.value!==null);
   status.textContent=result.video_count+' video(s) · '+valid.length+' plotted points (starting at 0).'+(result.cohort_start?' Collection: '+new Date(result.cohort_start).toLocaleDateString('en-ZA',{timeZone:'Africa/Johannesburg'})+' to '+new Date(result.cohort_end).toLocaleDateString('en-ZA',{timeZone:'Africa/Johannesburg'})+' (end excluded).':'');
   if(!valid.length){plot.append(make('p',result.video_count?'Not enough observed data in this range. Missing counts are not zero.':'No saved videos match this collection. Try another date or video.'));return;}
   draw(result.points,metric.selectedOptions[0].textContent);
   const t=make('table'),head=make('tr');for(const text of ['Observed (SAST)','Cumulative '+metric.value,'Coverage'])head.append(make('th',text));t.append(head);
   for(const point of result.points.slice(-100)){const row=make('tr');row.append(make('td',(point.origin?'Start (0) · ':'')+when(point.time)),make('td',point.value===null?'Unavailable':point.value.toLocaleString()),make('td',point.covered+'/'+point.total));t.append(row);}dataTable.append(t);if(result.points.length>100)dataTable.append(make('p','Showing the latest 100 plotted observations.'));
  }catch(error){if(sequence===version)status.textContent=error.message;}
 }
 const when=t=>new Date(t).toLocaleString('en-ZA',{timeZone:'Africa/Johannesburg'});
 function draw(points,label){
  const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox','0 0 840 310');svg.setAttribute('role','img');svg.setAttribute('aria-label','Cumulative '+label+' from 0 by actual observation time.');
  const node=(tag,attrs,text)=>{const e=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);if(text!==undefined)e.textContent=text;svg.append(e);return e;};
  const defs=document.createElementNS(ns,'defs'),grad=document.createElementNS(ns,'linearGradient');grad.setAttribute('id','ac-area');grad.setAttribute('x1','0');grad.setAttribute('y1','0');grad.setAttribute('x2','0');grad.setAttribute('y2','1');
  const s1=document.createElementNS(ns,'stop');s1.setAttribute('offset','0%');s1.setAttribute('stop-color','#b9ed80');s1.setAttribute('stop-opacity','0.30');
  const s2=document.createElementNS(ns,'stop');s2.setAttribute('offset','100%');s2.setAttribute('stop-color','#b9ed80');s2.setAttribute('stop-opacity','0.02');
  grad.append(s1,s2);defs.append(grad);svg.append(defs);
  const values=points.filter(p=>p.value!==null),times=points.map(p=>Date.parse(p.time)),lo=Math.min(...times),hi=Math.max(...times);
  const rawMax=Math.max(1,...values.map(p=>p.value));
  const rawStep=rawMax/4,mag=Math.pow(10,Math.floor(Math.log10(Math.max(0.25,rawStep)))),norm=rawStep/mag;
  const niceStep=(norm<=1?1:norm<=2?2:norm<=2.5?2.5:norm<=5?5:10)*mag;
  const top=Math.max(4,Math.ceil(rawMax/niceStep)*niceStep);
  const x=t=>100+(hi===lo ? .5 :(Date.parse(t)-lo)/(hi-lo))*710,y=v=>255-v/top*220;
  for(let i=0;i<=4;i++){const value=top*i/4,at=y(value);node('line',{x1:100,x2:810,y1:at,y2:at,stroke:i===0?'#596e57':'#334131','stroke-dasharray':i===0?'':'4 4'});node('text',{x:86,y:at+7,'text-anchor':'end',fill:i===0?'#b9ed80':'#f3faee','font-size':18,'font-weight':650},i===0?'0':new Intl.NumberFormat('en',{notation:'compact',maximumFractionDigits:1}).format(value));}
  for(let i=0;i<3;i++){const t=lo+(hi-lo)*i/2;node('text',{x:100+710*i/2,y:292,'text-anchor':i===0?'start':i===2?'end':'middle',fill:'#e5efdf','font-size':15,'font-weight':600},new Date(t).toLocaleString('en-ZA',{timeZone:'Africa/Johannesburg',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}));}
  let segment=[];const flush=()=>{if(segment.length>1){const firstX=segment[0].split(',')[0],lastX=segment[segment.length-1].split(',')[0];node('polygon',{points:[firstX+',255',...segment,lastX+',255'].join(' '),fill:'url(#ac-area)'});node('polyline',{points:segment.join(' '),fill:'none',stroke:'#b9ed80','stroke-width':3,'stroke-linecap':'round','stroke-linejoin':'round'});}segment=[];};
  for(const p of points){if(p.value===null){flush();continue;}segment.push(x(p.time)+','+y(p.value));}flush();
  for(const p of values){const point=node('circle',{cx:x(p.time),cy:y(p.value),r:values.length<200?4.2:2.2,fill:p.origin?'#101710':'#b9ed80',stroke:p.origin?'#b9ed80':'#0c120c','stroke-width':p.origin?2:1,tabindex:0});const text=(p.origin?'Start (0) · ':'')+when(p.time)+' SAST · '+p.value.toLocaleString()+' '+label+' · '+p.covered+'/'+p.total+' videos';point.setAttribute('aria-label',text);const tip=document.createElementNS(ns,'title');tip.textContent=text;point.append(tip);}
  plot.append(svg);
 }
 for(const control of [scope,video,metric,range,anchor])control.addEventListener('change',load);
 window.analyticsChart={setContext,clear};
})();
