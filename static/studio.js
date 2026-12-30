'use strict';
const $=id=>document.getElementById(id);
let state={sources:[]}, connection={}, csrf='', selected=null, editing=null, rendering=null, sending=null, pollBusy=false, previewEnd=null, toastTimer, resultsPath=null, postedChannel=null, postedReport=null;
const busy=s=>['downloading','inspecting','transcribing','rendering','cancelling','analysing_music','automatic'].includes(s?.state);
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;}
function button(text,fn,cls='secondary'){const b=el('button',cls,text);b.type='button';b.addEventListener('click',fn);return b;}
function toast(text){$('toast').textContent=text;$('toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').hidden=true,6500);}
async function api(path,options={}){const headers={...options.headers};if(options.method)headers['X-CSRF-Token']=csrf;const r=await fetch(path,{...options,headers});const d=await r.json();if(!r.ok)throw new Error(d.error||'Request failed.');return d;}
const post=(path,body={})=>api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
function current(){return state.sources.find(s=>s.id===selected);}
function clock(n){const m=Math.floor(n/60),s=(n%60).toFixed(1).padStart(4,'0');return `${m}:${s}`;}
async function load(){
  if(pollBusy)return;pollBusy=true;
  try{connection=await api('/api/state');csrf=connection.csrf;state=await api('/api/studio');if(!selected||!current())selected=state.sources[0]?.id;render();window.relaySounds?.refresh();window.relayMusic?.refresh();await loadLab();await loadPostedLab();}
  catch(e){toast(e.message);}finally{pollBusy=false;}
}
function select(id){selected=id;window.relayMusic?.reset();previewEnd=null;if(document.getElementById('cut-preview-times'))$('cut-preview-times').hidden=true;$('srt-text').value='';render();}
function render(){
  $('source-count').textContent=state.sources.length;$('source-empty').hidden=!!state.sources.length;
  const list=$('sources');list.replaceChildren();
  function sourceRemovable(s){
    if(['downloading','inspecting','transcribing','rendering','cancelling','analysing_music','automatic'].includes(s.state))return false;
    for(const e of s.exports||[]){
      if(['rendering','cancelling'].includes(e.state))return false;
      if(e.automatic&&e.automatic_decision==='pending'&&e.state==='ready')return false;
    }
    return true;
  }
  const anySent=state.sources.some(s=>{
    if(!sourceRemovable(s))return false;
    const unsent=(s.exports||[]).filter(e=>!e.review_archived_at&&e.state==='ready'&&e.automatic_decision!=='declined');
    return unsent.length===0;
  });
  $('clear-sent').hidden=!anySent;
  for(const s of state.sources){
    const wrap=el('div','source-entry');
    const b=button('',()=>select(s.id),'source-option'+(s.id===selected?' selected':''));b.append(el('strong','',s.filename),el('small','',s.state));wrap.append(b);
    if(sourceRemovable(s)){
      const rm=button('✕',async()=>{if(!confirm('Remove "'+s.filename+'" and all its local files? Library copies already sent stay saved.'))return;try{await post(`/api/studio/${s.id}/delete`);if(selected===s.id)selected=null;toast('Source removed.');await load();}catch(e){toast(e.message);};},'source-remove');rm.title='Remove this source';wrap.append(rm);
    }
    list.append(wrap);
  }
  const source=current();$('source-detail').hidden=!source;if(!source)return;for(const option of approachSelect.options)if(option.value==='campaign')option.disabled=!source.campaign;const campaignHint=document.getElementById('campaign-approach-hint');if(campaignHint)campaignHint.textContent=source.campaign?'Campaign-guided uses the saved brief to rank character/comedy, original musical and teaser signals where requested. Preserves complete speech and campaign limits. Review humour, music, spoilers and approved assets yourself.':'Attach a campaign to enable Campaign-guided clipping.';if(approachSelect.dataset.sourceId!==source.id){approachSelect.value=source.editing_approach||'tight';approachSelect.dataset.sourceId=source.id;}
  if($('source-campaign').dataset.sourceId!==source.id){$('source-campaign').value=source.campaign?.id||'';$('source-campaign').dataset.sourceId=source.id;}$('apply-source-campaign').disabled=busy(source);
  $('source-campaign-brief').textContent=campaignSummary(source.campaign);
  renderAutomaticPanel(source);
  renderPromptDirectorPanel(source);
  $('source-name').textContent=source.filename;$('source-status').textContent=source.state;
  $('source-error').textContent=source.error||'';$('source-info').textContent=source.info?`${clock(source.info.duration)} · ${source.info.width} × ${source.info.height} · original preserved`: 'Inspecting the source…';
  const src=`/api/studio/${source.id}/video`;if($('source-player').getAttribute('src')!==src)$('source-player').src=src;
  $('retry-inspect').hidden=!!source.info||busy(source);
  $('local-transcribe').disabled=busy(source)||!source.info||!source.info.audio||!state.local_transcription;
  $('import-srt').disabled=busy(source)||!source.info;$('add-moment').disabled=busy(source)||!source.info;
  refreshHooks.disabled=busy(source)||!source.transcript_count;
  refreshAiHooks.hidden=!(connection.setup?.gemini_configured||connection.setup?.groq_configured||connection.ai?.gemini_configured||connection.ai?.groq_configured);
  refreshAiHooks.disabled=busy(source)||!source.transcript_count;
  const rejectedCount=source.moments.filter(m=>m.feedback==='reject').length;
  $('remove-rejected').disabled=busy(source)||!rejectedCount;
  $('remove-rejected').textContent='Remove rejected cuts'+(rejectedCount?' ('+rejectedCount+')':'');
  $('transcript-status').textContent=source.transcript_count?`${source.transcript_count} timed cues · ${source.transcript_origin}`: 'No transcript yet. You can still select a cut manually.';
  if(source.state==='transcribing')$('transcript-status').textContent='Transcribing on this PC. The first run may download and load speech models.';
  const moments=$('moments');moments.replaceChildren();
  const automaticMomentIds=new Set(source.exports.filter(e=>e.automatic).map(e=>e.moment.id));const reviewMoments=source.moments.filter(m=>!(source.library_moment_ids||[]).includes(m.id)&&!automaticMomentIds.has(m.id));
  if(!reviewMoments.length)moments.append(el('p','hint','No cuts awaiting review. Run Gemini × Groq Prompt-to-Clips above, find moments, or add one manually.'));
  for(const moment of reviewMoments){
    const row=el('article','moment-row'+(moment.feedback==='reject'?' rejected':''));
    const tags=[];
    if(moment.prompt_match_score)tags.push(`MATCH ${Math.round(moment.prompt_match_score)}%`);
    if(moment.hook_strategy)tags.push(moment.hook_strategy==='flash_payoff_splice'?'FLASH PAYOFF':moment.hook_strategy==='climax_visual_tease'?'VISUAL CLIMAX TEASE':'CLEAN COLD OPEN');
    const fm=moment.render_recipe?.framing_mode;
    if(fm&&fm!=='auto')tags.push(fm==='vlog_action'?'VLOG & ACTION':fm==='podcast_hybrid'?'PODCAST HYBRID':fm==='fit'?'BLENDED FULL':'9:16 CROP');
    if(moment.render_recipe?.mini_edit_enabled)tags.push('MINI-EDIT');
    row.append(el('span','moment-kicker',`${clock(moment.start)} – ${clock(moment.end)} · ${(moment.end-moment.start).toFixed(1)}s · ${moment.feedback}`+(tags.length?' · '+tags.join(' · '):'')),el('h3','',moment.on_screen_hook||moment.hook));
    if(moment.prompt_match_reason)row.append(el('p','hint','Prompt match: '+moment.prompt_match_reason));
    if(moment.visual_note)row.append(el('p','hint','Gemini Vision: '+moment.visual_note));
    if(moment.note)row.append(el('p','',moment.note));
    if(moment.pacing_review?.speech_gaps?.length){const gaps=el('details');gaps.append(el('summary','Speech gaps ('+moment.pacing_review.gap_seconds.toFixed(1)+'s total)'));for(const gap of moment.pacing_review.speech_gaps)gaps.append(button('Preview '+clock(gap.start)+' – '+clock(gap.end),()=>preview(Math.max(moment.start,gap.start-.4),Math.min(moment.end,gap.end+.4))));row.append(gaps);}
    const actions=el('div','card-actions');actions.append(button('Preview cut',()=>preview(moment.start,moment.end)));
    for(const [decision,label] of [['keep','Keep'],['reject','Reject']])actions.append(button(label,async()=>{try{await post(`/api/studio/${source.id}/moments`,{...moment,feedback:decision});await load();}catch(e){toast(e.message);}}));
    actions.append(button('Render clip',()=>{rendering=moment.id;$('editorial-review').checked=false;const blockZoom=source.zoom_policy?.allowed===false;$('zoom-rule-note').textContent=source.zoom_policy?.reason||'';$('zoom-rule-note').hidden=!source.zoom_policy?.reason;$('use-zoom-cuts').checked=!blockZoom&&source.zoom_policy?.default_on!==false;$('use-zoom-cuts').disabled=blockZoom;$('use-auto-reframe').disabled=source.campaign?.layout==='fit';$('use-auto-reframe').checked=!$('use-auto-reframe').disabled;const rec=moment.render_recipe||{};if($('framing-mode'))$('framing-mode').value=(source.campaign?.layout==='fit')?'fit':(['auto','vlog_action','podcast_hybrid','fit','crop'].includes(rec.framing_mode)?rec.framing_mode:($('prompt-framing-mode')?.value||'auto'));if($('caption-density'))$('caption-density').value=(rec.caption_density==='full'||rec.caption_density==='keywords')?rec.caption_density:'keywords';if(rec.caption_style&&$('caption-style')?.querySelector(`option[value="${rec.caption_style}"]`))$('caption-style').value=rec.caption_style;$('use-trim-silence').disabled=!source.transcript_count;if(!source.transcript_count)$('use-trim-silence').checked=false;$('use-sound-effects').checked=!!moment.sfx?.length;$('burn-captions').checked=source.campaign?.captions==='off'?false:!!source.transcript_count;$('burn-captions').disabled=!!source.campaign&&source.campaign.captions!=='optional';$('render-error').textContent=source.campaign?.layout==='fit'?'Campaign preserves the frame: only the full-frame version will render.':'';$('render-dialog').showModal();}));
    for(const b of actions.children)b.disabled=busy(source)||(b.textContent==='Render clip'&&moment.feedback!=='keep');
    row.append(actions);moments.append(row);
  }
  const exports=$('exports');exports.replaceChildren();
  const isMissingWarning=w=>/\b(no burned captions|missing|failed|error|could not|exceeds)\b/i.test(w)&&!/voyager media review is not installed|automatic draft:/i.test(w);
  for(const entry of source.exports.filter(e=>!e.review_archived_at&&e.automatic_decision!=='declined')){
    const row=el('article','export-entry');
    const styleSuffix=entry.captions?' · '+(entry.moment.caption_style||'standard').replaceAll('_',' '):'';
    const coTag=entry.prompt_generated?' · CO-DIRECTOR':'';
    const stageText=entry.state==='rendering'&&entry.progress_stage?`Rendering (${entry.progress_stage})`:(entry.state==='ready'?'Ready':entry.state);
    row.append(el('h3','',entry.moment.on_screen_hook||entry.moment.hook),el('p',entry.state==='rendering'?'busy':'hint',stageText+styleSuffix+coTag));
    if(entry.state==='error')row.append(el('p','card-error',entry.error||source.error||'Render failed. Retry rendering this moment.'));
    for(const warning of (entry.warnings||[]).filter(isMissingWarning))row.append(el('p','card-error',warning));
    const manage=el('div','card-actions');
    if(entry.state==='rendering'||entry.state==='cancelling'){
      const cancel=button(entry.state==='cancelling'?'Cancelling…':'Cancel render',async()=>{cancel.disabled=true;try{await post(entry.automatic?`/api/studio/${source.id}/automatic/cancel`:`/api/studio/${source.id}/exports/${entry.id}/cancel`);toast('Cancellation requested. Wait for the render to stop.');await load();}catch(e){toast(e.message);cancel.disabled=false;}});cancel.disabled=entry.state==='cancelling';manage.append(cancel);
    }else{
      if(['error','interrupted','cancelled'].includes(entry.state)){
        const retry=button('Retry render',async()=>{retry.disabled=true;try{await post(`/api/studio/${source.id}/exports/${entry.id}/retry`);toast('Retrying render on this PC.');await load();}catch(e){toast(e.message);retry.disabled=false;}});
        retry.disabled=busy(source);manage.append(retry);
      }
      if(!entry.automatic||entry.automatic_decision!=='pending')manage.append(button('Delete export',async()=>{if(!confirm('Delete this export and its rendered files? Original footage and copies already sent to your library stay saved.'))return;try{await post(`/api/studio/${source.id}/exports/${entry.id}/delete`);toast('Export deleted.');await load();}catch(e){toast(e.message);}}));
    }
    row.append(manage);
    if(entry.state==='ready'){
      const grid=el('div','export-grid');
      for(const [variant,label] of [['crop','1. Full-screen crop'],['fit','2. Full frame + blur']]){
        if(!(entry.variants||['crop','fit']).includes(variant))continue;
        const box=el('div');box.append(el('p','',label));const video=el('video');video.controls=true;video.preload='none';const path=`/api/studio/${source.id}/exports/${entry.id}/${variant}`;video.src=path;box.append(video);
        const actions=el('div','card-actions'),a=el('a','secondary','Download MP4');a.href=path+'?download=1';actions.append(a);if(entry.automatic&&entry.automatic_decision==='pending'){const accept=button('Accept → Video Library',async()=>{const platforms=connection.settings.platforms||[];if(!confirm('I watched the entire clip: engaging opening, funny or active action, clean ending, accurate captions/audio and campaign rules reviewed. Add a draft for '+(platforms.join(' + ')||'manual posting')+'? Nothing will publish.'))return;try{await post(`/api/studio/${source.id}/exports/${entry.id}/decision`,{decision:'accept',reviewed:true,platforms});toast('Accepted into Video Library. Nothing was posted.');await load();}catch(e){toast(e.message);}});const decline=button('Decline',async()=>{try{await post(`/api/studio/${source.id}/exports/${entry.id}/decision`,{decision:'decline'});toast('Declined. Original footage and decision history preserved.');await load();}catch(e){toast(e.message);}});accept.disabled=busy(source);decline.disabled=busy(source);actions.append(accept,decline);}else actions.append(button('Send to library',()=>openSend(path)),button('Record stats',()=>openResults(path)));
        if(state.squidswift_available){const edit=button('Edit in SquidSwift',async()=>{edit.disabled=true;try{const result=await post(path+'/squidswift');toast(result.message);}catch(e){toast(e.message);}finally{edit.disabled=false;}});actions.append(edit);box.append(el('p','hint','SquidSwift edits stay separate. Export a new MP4 there, then import it into Relay’s video library. Campaign rules still need your review.'));}
        box.append(actions);grid.append(box);
      }row.append(grid);
      const srt=el('a','hint','Download captions (SRT)');srt.href=`/api/studio/${source.id}/exports/${entry.id}/captions?download=1`;row.append(srt);
    }exports.append(row);
  }
}
let previewStart=null,previewStop=null;
const previewTimes=el('div','studio-panel');previewTimes.id='cut-preview-times';previewTimes.hidden=true;
const previewLabel=el('p','hint'),previewProgress=el('progress');previewProgress.style.width='100%';previewProgress.setAttribute('aria-label','Selected cut playback progress');
const sourceTrack=el('div','cut-source-track'),cutRegion=el('div','cut-selected-region'),startMarker=el('span','cut-marker start'),endMarker=el('span','cut-marker end'),playhead=el('span','cut-playhead');
sourceTrack.setAttribute('aria-hidden','true');sourceTrack.append(cutRegion,startMarker,endMarker,playhead);
const sourceScrub=el('input');sourceScrub.type='range';sourceScrub.min=0;sourceScrub.step=.1;sourceScrub.style.width='100%';sourceScrub.setAttribute('aria-label','Seek in full source footage');sourceScrub.addEventListener('input',()=>{$('source-player').currentTime=Number(sourceScrub.value);updatePreviewTimes();});
const boundaryButtons=el('div','card-actions'),jumpStart=button('Jump to cut start',()=>{$('source-player').currentTime=previewStart;}),jumpEnd=button('Jump to cut end',()=>{$('source-player').currentTime=previewStop;});boundaryButtons.append(jumpStart,jumpEnd);
const stopLabel=el('label','check'),stopAtEnd=el('input');stopAtEnd.type='checkbox';stopLabel.append(stopAtEnd,document.createTextNode('Stop playback at the selected cut’s end'));
previewTimes.append(el('strong','','Selected cut in the full footage'),previewLabel,sourceTrack,sourceScrub,boundaryButtons,stopLabel,previewProgress);$('source-player').after(previewTimes);
function updatePreviewTimes(){
  if(previewTimes.hidden||previewStart===null)return;
  const player=$('source-player'),now=player.currentTime,duration=Number.isFinite(player.duration)?player.duration:current()?.info?.duration;
  previewLabel.textContent=`START ${clock(previewStart)} · Playing ${clock(now)} · END ${clock(previewStop)} · Length ${(previewStop-previewStart).toFixed(1)}s${now>=previewStop?' · Past the selected cut':now<previewStart?' · Before the selected cut':''}`;
  previewProgress.max=previewStop-previewStart;previewProgress.value=Math.max(0,Math.min(previewStop,now)-previewStart);
  jumpStart.textContent='Start '+clock(previewStart);jumpEnd.textContent='End '+clock(previewStop);
  if(duration>0){const a=100*previewStart/duration,b=100*previewStop/duration;cutRegion.style.left=a+'%';cutRegion.style.width=(b-a)+'%';startMarker.style.left=a+'%';endMarker.style.left=b+'%';startMarker.title='Cut starts '+clock(previewStart);endMarker.title='Cut ends '+clock(previewStop);playhead.style.left=Math.max(0,Math.min(100,100*now/duration))+'%';sourceScrub.max=duration;sourceScrub.value=now;sourceScrub.setAttribute('aria-valuetext',clock(now)+' of '+clock(duration));}
}
function preview(start,end){const player=$('source-player');previewStart=Number(start);previewStop=Number(end);previewTimes.hidden=false;player.currentTime=previewStart;previewEnd=previewStop;updatePreviewTimes();player.scrollIntoView({block:'center',behavior:'smooth'});player.play().catch(e=>toast(e.message));}
$('source-player').addEventListener('timeupdate',()=>{if(stopAtEnd.checked&&previewEnd!==null&&$('source-player').currentTime>=previewEnd){const stop=previewEnd;previewEnd=null;$('source-player').pause();$('source-player').currentTime=stop;}updatePreviewTimes();});
$('source-player').addEventListener('loadedmetadata',updatePreviewTimes);
stopAtEnd.addEventListener('change',()=>{previewEnd=stopAtEnd.checked?previewStop:null;});
function openMoment(moment){editing=moment?.id||null;const source=current(),form=$('moment-form');const values=moment||{start:0,end:Math.min(40,source.info.duration),hook:'Selected moment',crop_x:50,feedback:'unreviewed',note:''};for(const field of ['start','end','hook','crop_x','feedback','note'])form.elements[field].value=values[field]??'';$('moment-error').textContent='';$('moment-dialog').showModal();window.relayEditor?.open(moment);}
function openSend(path){sending=path;$('send-error').textContent='';const group=$('send-accounts');group.replaceChildren();for(const p of ['youtube','instagram']){const a=connection.accounts[p]||{};const label=el('label','check'),input=el('input');input.type='checkbox';input.value=p;input.name='destination';input.checked=(connection.settings.platforms||[]).includes(p);label.append(input,document.createTextNode((p==='youtube'?'YouTube':'Instagram')+' · '+(a.connected?a.name:'Not connected')));group.append(label);}$('send-dialog').showModal();}
for(const b of document.querySelectorAll('[data-close]'))b.addEventListener('click',()=>$(b.dataset.close).close());
$('open-source').addEventListener('click',()=>{$('source-form-error').textContent='';$('source-dialog').showModal();});
function uploadWithProgress(url,formData,onProgress){
  return new Promise((resolve,reject)=>{
    const xhr=new XMLHttpRequest();xhr.open('POST',url);xhr.setRequestHeader('X-CSRF-Token',csrf);
    xhr.upload.onprogress=e=>{if(e.lengthComputable&&onProgress)onProgress(e.loaded,e.total);};
    xhr.onload=()=>{let d={};try{d=JSON.parse(xhr.responseText||'{}');}catch{}if(xhr.status>=200&&xhr.status<300)resolve(d);else reject(new Error(d.error||'Upload failed.'));};
    xhr.onerror=()=>reject(new Error('Upload interrupted. Check that Relay is running.'));
    xhr.send(formData);
  });
}
$('pick-local-source').addEventListener('click',async()=>{
  const b=$('pick-local-source');b.disabled=true;$('source-form-error').textContent='';
  try{
    const picked=await post('/api/studio/sources/pick-local');
    if(picked.cancelled||!picked.path)return;
    const form=$('source-form');
    const result=await post('/api/studio/sources/local',{path:picked.path,campaign_id:form.elements.campaign_id.value,auto_find:form.elements.auto_find.checked});
    selected=result.id;$('source-dialog').close();form.reset();toast('Local source linked instantly (no copy). It will not publish.');await load();
  }catch(err){$('source-form-error').textContent=err.message;}finally{b.disabled=false;}
});
$('source-form').addEventListener('submit',async e=>{e.preventDefault();e.submitter.disabled=true;$('source-form-error').textContent='';const prog=$('source-upload-progress'),stat=$('source-upload-status');try{const file=e.target.elements.video.files[0];if(file&&(file.size<64*1024||file.size>10*1024**3))throw new Error('Choose a source video between 64 KB and 10 GB.');prog.hidden=false;stat.hidden=false;prog.value=0;stat.textContent='Starting upload…';const result=await uploadWithProgress('/api/studio/sources',new FormData(e.target),(loaded,total)=>{const pct=Math.min(100,Math.round(loaded*100/Math.max(1,total)));prog.value=pct;const mb=v=>(v/1048576).toFixed(0)+' MB';stat.textContent=`Uploading… ${pct}% (${mb(loaded)} / ${mb(total)})`;});selected=result.id;$('source-dialog').close();e.target.reset();toast('Source imported. It will not publish.');await load();}catch(err){$('source-form-error').textContent=err.message;}finally{prog.hidden=true;stat.hidden=true;e.submitter.disabled=false;}});
$('retry-inspect').addEventListener('click',async()=>{try{await post(`/api/studio/${selected}/inspect`);await load();}catch(e){toast(e.message);}});
$('local-transcribe').addEventListener('click',async()=>{try{await post(`/api/studio/${selected}/transcribe`);await load();}catch(e){toast(e.message);}});
$('srt-file').addEventListener('change',async()=>{const f=$('srt-file').files[0];if(f){if(f.size>2_000_000){toast('Choose an SRT smaller than 2 MB.');return;}$('srt-text').value=await f.text();}});
$('load-transcript').addEventListener('click',async()=>{try{const result=await api(`/api/studio/${selected}/transcript`);$('srt-text').value=result.srt;}catch(e){toast(e.message);}});
$('import-srt').addEventListener('click',async()=>{try{await post(`/api/studio/${selected}/transcript`,{srt:$('srt-text').value});toast('Transcript saved; candidate cuts are ready for review.');await load();}catch(e){toast(e.message);}});
$('remove-rejected').addEventListener('click',async()=>{const id=selected;$('remove-rejected').disabled=true;try{const result=await post(`/api/studio/${id}/moments/remove-rejected`);toast(result.removed+' rejected cut(s) removed. Kept cuts and exports are preserved.');await load();}catch(e){toast(e.message);render();}});
$('add-moment').addEventListener('click',()=>openMoment(null));
const refreshHooks=button('Find hook-first moments (Local)',async()=>{refreshHooks.disabled=true;try{const result=await post(`/api/studio/${selected}/suggest`,{approach:document.getElementById('clipping-approach').value});toast(result.message);await load();}catch(e){toast(e.message);}finally{refreshHooks.disabled=false;}});
const refreshAiHooks=button('✨ Suggest moments (Gemini AI)',async()=>{refreshAiHooks.disabled=true;try{const result=await post(`/api/studio/${selected}/suggest-ai`);toast(result.message);await load();}catch(e){toast(e.message);}finally{refreshAiHooks.disabled=false;}});refreshAiHooks.hidden=true;
const suggestRow=el('div','card-actions');suggestRow.append(refreshHooks,refreshAiHooks);
const approachLabel=el('label','','Clipping approach'),approachSelect=el('select');approachSelect.id='clipping-approach';for(const [value,text] of [['tight','Tight · aim for 15–30 seconds'],['balanced','Balanced · more context'],['loop','Loop-friendly · short tail, complete speech'],['campaign','Campaign-guided · follow attached creative brief']])approachSelect.add(new Option(text,value));approachLabel.append(approachSelect);const campaignHint=el('p','hint');campaignHint.id='campaign-approach-hint';approachLabel.append(campaignHint);$('add-moment').parentElement.after(approachLabel,suggestRow,el('p','hint','Campaign constraints take priority. Hook and pacing checks use transcript evidence; review visual action and context before posting. No preset guarantees reach or retention.'));
$('preview-moment').addEventListener('click',()=>{const f=$('moment-form');$('moment-dialog').close();preview(f.elements.start.value,f.elements.end.value);});
$('moment-form').addEventListener('submit',async e=>{e.preventDefault();e.submitter.disabled=true;try{await post(`/api/studio/${selected}/moments`,{...Object.fromEntries(new FormData(e.target)),id:editing});$('moment-dialog').close();await load();}catch(err){$('moment-error').textContent=err.message;}finally{e.submitter.disabled=false;}});
$('render-form').addEventListener('submit',async e=>{e.preventDefault();e.submitter.disabled=true;try{await post(`/api/studio/${selected}/render`,{moment_id:rendering,editorial_review:$('editorial-review').checked,captions:$('burn-captions').checked,caption_style:$('caption-style').value,caption_density:$('caption-density')?.value||'keywords',framing_mode:$('framing-mode')?.value||'auto',zoom_cuts:$('use-zoom-cuts').checked,auto_reframe:$('use-auto-reframe').checked,trim_silence:$('use-trim-silence').checked,sound_effects:$('use-sound-effects').checked,optical_flow:$('use-optical-flow').checked,smart_hdr:$('use-smart-hdr').checked});$('render-dialog').close();toast('Rendering on this PC (1080p / 4K).');await load();}catch(err){$('render-error').textContent=err.message;}finally{e.submitter.disabled=false;}});
function renderPromptDirectorPanel(source){
  const btn=$('run-prompt-clips'),status=$('prompt-director-status'),sum=$('prompt-director-summary');
  if(!btn)return;
  const aiReady=!!(connection.setup?.gemini_configured||connection.setup?.groq_configured||connection.ai?.gemini_configured||connection.ai?.groq_configured);
  btn.disabled=busy(source)||!source?.info||!aiReady;
  if(!aiReady)status.textContent='Configure Groq or Gemini API keys in Settings to use Prompt Co-Director.';
  else if(busy(source)&&source.progress_stage)status.textContent=`${source.progress_stage}${source.progress_pct?` (${source.progress_pct}%)`:''}`;
  else status.textContent='';
  const lpr=source?.last_prompt_run;
  if(lpr&&lpr.prompt){
    const parts=[`${lpr.co_director_label||'Gemini × Groq Co-Director'}`];
    if(lpr.scout_query)parts.push(`Scout: "${lpr.scout_query}" (${lpr.scout_count||0} refs)`);
    if(lpr.rendered_count!==undefined)parts.push(`Rendered: ${lpr.rendered_count}`);
    if(lpr.sent_clip_ids?.length)parts.push(`${lpr.sent_clip_ids.length} in Video Library`);
    sum.textContent=`${parts.join(' · ')} — ${lpr.director_summary||lpr.prompt}`;
    sum.hidden=false;
  }else if(sum){sum.hidden=true;}
}
if($('prompt-preset-chips'))$('prompt-preset-chips').addEventListener('click',e=>{const b=e.target.closest('button[data-prompt]');if(b&&$('prompt-clips-input'))$('prompt-clips-input').value=b.dataset.prompt;});
if($('run-prompt-clips'))$('run-prompt-clips').addEventListener('click',async()=>{
  const prompt=($('prompt-clips-input')?.value||'').trim();
  if(prompt.length<3){toast('Describe the type of clip you want (at least a few words).');return;}
  const btn=$('run-prompt-clips');btn.disabled=true;
  try{
    const fm=$('prompt-framing-mode')?.value||'auto';
    const autoRender=!!$('prompt-auto-render')?.checked;
    const payload={prompt,clip_count:Number($('prompt-clip-count')?.value||3),auto_render:autoRender,auto_send_to_library:autoRender,captions:!!$('prompt-burn-captions')?.checked};
    if(fm!=='auto')payload.framing_mode=fm;
    await post(`/api/studio/${selected}/prompt-clips`,payload);
    toast(autoRender?'Gemini × Groq × Scout Co-Director started — finding clips & rendering on this PC!':'Gemini × Groq × Scout Co-Director started — building hooks for review!');
    await load();
  }catch(e){toast(e.message);}finally{renderPromptDirectorPanel(current());}
});
$('send-form').addEventListener('submit',async e=>{e.preventDefault();e.submitter.disabled=true;try{await post(sending+'/send',{platforms:[...document.querySelectorAll('[name=destination]:checked')].map(b=>b.value)});$('send-dialog').close();toast('Added to your library and removed from Review cuts and exports. Nothing was posted.');await load();}catch(err){$('send-error').textContent=err.message;}finally{e.submitter.disabled=false;}});
function labChoice(){return {platform:$('lab-platform').value,window_hours:Number($('lab-window').value)};}
async function loadLab(){
  const choice=labChoice(), lab=await api('/api/studio/engagement?platform='+choice.platform+'&window_hours='+choice.window_hours);
  let text=`${lab.moments}/${lab.required_moments} distinct moments · ${lab.sources}/${lab.required_sources} source videos · ${lab.rows} observations.`;
  if(lab.model){text+=' Experimental holdout error: '+lab.model.model_mae.toFixed(3)+' vs average baseline '+lab.model.baseline_mae.toFixed(3)+' (lower is better). '+(lab.model.active?'Model available for review.':'Model did not beat the baseline; ranking stays unchanged.');}
  else text+=' No trained model yet.';
  $('lab-status').textContent=text;
  $('train-engagement').disabled=lab.moments<lab.required_moments||lab.sources<lab.required_sources;
  $('rank-engagement').disabled=!lab.model?.active||!current()?.moments.length||busy(current());
}
function openResults(path){resultsPath=path;const form=$('results-form');form.reset();form.elements.platform.value=$('lab-platform').value;form.elements.window_hours.value=$('lab-window').value;$('results-error').textContent='';$('results-dialog').showModal();}
for(const id of ['lab-platform','lab-window'])$(id).addEventListener('change',()=>loadLab().catch(e=>toast(e.message)));
$('train-engagement').addEventListener('click',async()=>{try{await post('/api/studio/engagement/train',labChoice());await loadLab();toast('Training and held-out evaluation complete.');}catch(e){toast(e.message);}});
$('rank-engagement').addEventListener('click',async()=>{try{await post(`/api/studio/${selected}/rank`,labChoice());await load();}catch(e){toast(e.message);}});
$('results-form').addEventListener('submit',async e=>{e.preventDefault();e.submitter.disabled=true;try{const body=Object.fromEntries(new FormData(e.target));body.window_hours=Number(body.window_hours);await post(resultsPath+'/results',body);$('results-dialog').close();await loadLab();toast('Real results saved.');}catch(err){$('results-error').textContent=err.message;}finally{e.submitter.disabled=false;}});

const postStages={watching_for_1k:'Tracking until 1,000 views',awaiting_statistics:'Waiting for statistics',awaiting_publication:'Public status not confirmed',collecting_first_week:'1K+ hit · Collecting first-week stats',waiting_for_watch_report:'1K+ hit · Waiting for fresh watch report',too_few_observed_plays:'Below 1,000 plays',missing_clip_duration:'Clip duration unavailable',check_watch_measurement:'Check watch measurement',missed_comparable_window:'1K+ hit · Stats tracked',review_captured:'1K+ comparable snapshot saved'};
async function loadPostedLab(){
  const index=await api('/api/post-lab');const select=$('posted-lab-channel');
  if(!index.channels.some(c=>c.key===postedChannel))postedChannel=index.channels[0]?.key;
  select.replaceChildren(...index.channels.map(c=>{const option=el('option','',c.name+' · '+c.platform);option.value=c.key;return option;}));
  select.value=postedChannel||'';
  if(!postedChannel){$('posted-lab-summary').textContent='Connect a channel to start automatic 1K+ post tracking.';$('collect-lab-channel').disabled=true;$('rank-lab-channel').disabled=true;$('clear-lab-channel').disabled=true;return;}
  postedReport=await api('/api/post-lab/channels/'+encodeURIComponent(postedChannel));
  const report=postedReport;
  const watching=report.watching_count||0;
  $('posted-lab-summary').textContent=`${report.posts.length} video${report.posts.length===1?'':'s'} in Lab (1,000+ views) · ${watching} posted video${watching===1?'':'s'} tracked in background waiting for 1K · ${report.comparable_moments} comparable moments · ${report.training_moments}/${report.required_moments} training moments. Tracking since ${new Date(report.cutover).toLocaleString('en-ZA',{timeZone:'Africa/Johannesburg'})} SAST.`;
  $('posted-lab-patterns').replaceChildren(...report.patterns.map(text=>el('p','hint',text)));
  $('posted-lab-model').textContent=report.model?'Experimental channel model '+(report.model.active?'passed the baseline comparison.':'did not beat the baseline; it is not used for ranking.')+' Holdout error '+report.model.model_mae.toFixed(3)+' versus '+report.model.baseline_mae.toFixed(3)+'.':'No trained automatic model yet. Results will be checked after each collection.';
  $('collect-lab-channel').disabled=false;$('rank-lab-channel').disabled=!report.model?.active||!current()?.moments.length||busy(current());
  $('clear-lab-channel').disabled=!(report.total_tracked||report.posts.length);
  const list=$('posted-lab-posts');list.replaceChildren();
  if(!report.posts.length)list.append(el('p','hint','No posted videos have crossed 1,000 views yet. Relay automatically promotes any post here the moment it hits 1K+ views.'));
  for(const post of [...report.posts].sort((a,b)=>b.submitted_at.localeCompare(a.submitted_at))){
    const card=el('article','moment-row');card.append(el('span','moment-kicker',postStages[post.status]||post.status),el('h3','',post.title));
    const metrics=post.latest_metrics||{};
    card.append(el('p','',`${metrics.views==null?'—':Number(metrics.views).toLocaleString()} latest views · ${metrics.average_watch_seconds==null?'—':Number(metrics.average_watch_seconds).toFixed(2)+'s'} latest average watch · ${post.duration??'—'}s clip`));
    card.append(el('p','',post.comparison));
    for(const finding of post.findings)card.append(el('p','hint',finding));
    if(post.review)card.append(el('p','hint',post.review.protocol+' · '+post.review.measurement));
    if(post.url?.startsWith('https://')){const a=el('a','','Open posted video ↗');a.href=post.url;a.target='_blank';a.rel='noopener noreferrer';card.append(a);}
    list.append(card);
  }
}
$('posted-lab-channel').addEventListener('change',()=>{postedChannel=$('posted-lab-channel').value;loadPostedLab().catch(e=>toast(e.message));});
$('collect-lab-channel').addEventListener('click',async()=>{try{await post('/api/automatic-analytics/collect',{channel:postedChannel});toast('Read-only collection started; lab results update when it finishes.');}catch(e){toast(e.message);}});
$('rank-lab-channel').addEventListener('click',async()=>{try{await post(`/api/studio/${selected}/rank`,{channel:postedChannel});await load();toast('Suggestions ranked with this channel’s validated model.');}catch(e){toast(e.message);}});
$('clear-lab-channel').addEventListener('click',async()=>{if(!confirm('Clear tracked Engagement Lab videos for this channel? Future posts crossing 1,000 views will still be tracked automatically.'))return;try{const r=await post('/api/post-lab/clear',{channel:postedChannel});toast(`Cleared ${r.removed} tracked lab video${r.removed===1?'':'s'}.`);await loadPostedLab();}catch(e){toast(e.message);}});
function campaignSummary(plan){
  if(!plan)return 'No campaign attached. Standard Clip Studio settings apply.';
  return `${plan.title}\n${plan.description}\n\nCut length: ${plan.min_seconds}–${plan.max_seconds}s · Captions: ${plan.captions} · Frame: ${plan.layout==='fit'?'preserve entire frame':'crop + full frame'}\nTopic matching uses words in the campaign description, not visual understanding.\n${plan.rules_complete?'Complete saved rules attached; review linked materials and any later updates.\n':plan.requirements_locked?'Some source requirements are locked; paste them in Campaigns before refreshing this brief.\n':''}${plan.stale?'Saved source snapshot: check the original for changes.\n':''}\nRules to review:\n${plan.rules.join('\n')}\n${plan.mentioned_hashtags.length?'Mentioned hashtags (review before posting): '+plan.mentioned_hashtags.join(' '):''}`;
}
let discoveredCampaignSources=[];
function renderCampaignSourcesList(){
  const list=$('campaign-sources-list'),q=($('campaign-sources-filter').value||'').trim().toLowerCase();
  list.replaceChildren();
  const filtered=discoveredCampaignSources.filter(it=>!q||it.title.toLowerCase().includes(q));
  $('campaign-sources-filter').hidden=discoveredCampaignSources.length<5;
  for(const it of filtered){
    const row=el('div','result');row.style.gap='10px';
    const info=el('div');info.append(el('strong','',it.title),el('div','hint',it.note));info.style.minWidth='0';info.style.flex='1';
    row.append(info);
    if(it.downloadable){
      const dl=button('⬇ Import',async()=>{
        dl.disabled=true;$('source-form-error').textContent='';
        try{
          const key=$('import-campaign').value;
          const autoFind=$('source-form').elements.auto_find.checked;
          const res=await post(`/api/studio/campaigns/${key}/fetch-source`,{source_id:it.id,auto_find:autoFind});
          selected=res.id;$('source-dialog').close();toast(`Downloading "${it.filename}" into Clip Studio…`);await load();
        }catch(e){$('source-form-error').textContent=e.message;dl.disabled=false;}
      });
      row.append(dl);
    }else{
      const a=el('a','secondary','Open ↗');a.href=it.url;a.target='_blank';a.rel='noopener noreferrer';row.append(a);
    }
    list.append(row);
  }
}
async function loadCampaignSources(key,refresh=false){
  const box=$('campaign-sources-box'),status=$('campaign-sources-status'),list=$('campaign-sources-list');
  if(!key){box.hidden=true;discoveredCampaignSources=[];list.replaceChildren();return;}
  box.hidden=false;status.textContent='Scanning campaign rules and public Drive folders for videos…';list.replaceChildren();
  try{
    const res=await api(`/api/studio/campaigns/${key}/sources`+(refresh?'?refresh=1':''));
    if($('import-campaign').value!==key)return;
    discoveredCampaignSources=res.sources||[];
    status.textContent=discoveredCampaignSources.length?`Found ${discoveredCampaignSources.length} video link${discoveredCampaignSources.length===1?'':'s'} in this campaign’s saved brief.`:'No direct video or public Google Drive links found in saved rules yet. Paste the campaign’s Drive/video links under Campaigns → View details first.';
    renderCampaignSourcesList();
  }catch(e){if($('import-campaign').value===key)status.textContent=e.message;}
}
$('campaign-sources-filter').addEventListener('input',renderCampaignSourcesList);
$('refresh-campaign-sources').addEventListener('click',()=>loadCampaignSources($('import-campaign').value,true));
async function initCampaigns(){
  const listing=await api('/api/campaigns');
  for(const id of ['import-campaign','source-campaign']){const select=$(id);select.replaceChildren(new Option('No campaign',''));for(const c of listing.data)select.add(new Option(c.title,c.id));}
  $('import-campaign').addEventListener('change',async()=>{const key=$('import-campaign').value;$('import-campaign-brief').textContent=key?'Reading campaign instructions…':'Standard editing; automatic campaign transcription is off.';loadCampaignSources(key);if(!key)return;try{const plan=await api('/api/studio/campaigns/'+key);if($('import-campaign').value===key)$('import-campaign-brief').textContent=campaignSummary(plan);}catch(e){if($('import-campaign').value===key)$('import-campaign-brief').textContent=e.message;}});
  const requested=new URLSearchParams(location.search).get('campaign');
  if(requested&&listing.data.some(c=>c.id===requested)){$('import-campaign').value=requested;$('import-campaign').dispatchEvent(new Event('change'));$('source-dialog').showModal();}
}
$('apply-source-campaign').addEventListener('click',async()=>{try{await post(`/api/studio/${selected}/campaign`,{campaign_id:$('source-campaign').value});delete $('source-campaign').dataset.sourceId;await load();toast('Campaign brief attached. New suggestions and renders use these rules.');}catch(e){toast(e.message);}});
const drop=$('studio-drop'),fileInput=$('source-form').elements.video;
drop.addEventListener('click',()=>fileInput.click());drop.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();fileInput.click();}});
for(const type of ['dragenter','dragover'])drop.addEventListener(type,e=>{e.preventDefault();drop.classList.add('dragging');});
drop.addEventListener('dragleave',()=>drop.classList.remove('dragging'));
drop.addEventListener('drop',e=>{e.preventDefault();drop.classList.remove('dragging');if(e.dataTransfer.files.length!==1){$('source-form-error').textContent='Drop one MP4 at a time.';return;}fileInput.files=e.dataTransfer.files;$('source-form').requestSubmit();});
(async()=>{try{await initCampaigns();}catch(e){toast('Campaigns unavailable: '+e.message);}await load();})();
setInterval(()=>{if(!document.hidden&&[...document.querySelectorAll('video')].every(v=>v.paused)&&![...document.querySelectorAll('dialog')].some(d=>d.open)&&!['TEXTAREA','INPUT','SELECT'].includes(document.activeElement?.tagName))load();},5000);

// Approximate appearance preview; exported captions use measured output pixels.
const captionStyleDemo=el('div');captionStyleDemo.setAttribute('aria-label','Caption appearance preview');
captionStyleDemo.style.cssText='background:linear-gradient(135deg,#273f43,#111820);padding:32px 16px;border-radius:12px;text-align:center;margin:12px 0;min-height:110px;display:grid;place-items:center';
$('caption-style').parentElement.after(captionStyleDemo);
function updateCaptionStyleDemo(){
  const style=$('caption-style').value,wording=el('span');
  wording.style.cssText='font-family:Arial,sans-serif;font-weight:800;font-size:24px;color:white;line-height:1.3;';
  wording.textContent=(style==='cinema'||style==='editorial_italic')?'This is the moment.':'THIS IS THE MOMENT';
  if(style==='bold_pop'||style==='comic_punch')wording.style.cssText+='font-size:30px;-webkit-text-stroke:1px black;text-shadow:2px 3px 0 black;';
  if(style==='comic_punch')wording.style.color='#ffe066';
  if(style==='doom_editorial'||style==='cinema_serif')wording.style.cssText+='font-family:Georgia,serif;letter-spacing:0.12em;text-shadow:0 2px 6px #000c;';
  if(style==='editorial_italic')wording.style.cssText+='font-family:Georgia,serif;font-style:italic;background:#0006;padding:6px 12px;text-shadow:0 2px 5px #000c;';
  if(style==='gothic_aura')wording.style.cssText+='font-family:Georgia,serif;font-size:28px;text-shadow:0 2px 8px #000d;';
  if(style==='cinema'||style==='standard'||style==='doom_editorial')wording.style.cssText+='background:#0007;padding:8px 12px;font-size:21px;';
  if(style==='mint_focus'||style==='highlight_reveal'||style==='doom_editorial'||style==='gothic_aura'){wording.replaceChildren(document.createTextNode('THIS IS THE '));const active=el('span','','MOMENT');active.style.color=style==='mint_focus'?'#83ffbf':style==='doom_editorial'?'#50f0a4':style==='gothic_aura'?'#f24c30':'yellow';wording.append(active);}
  captionStyleDemo.replaceChildren(wording);captionStyleDemo.title='Appearance preview only. Exports rotate through all caption styles automatically; actual captions follow transcript timing and export resolution.';
}
$('caption-style').addEventListener('change',updateCaptionStyleDemo);updateCaptionStyleDemo();
$('clear-sent').addEventListener('click',async()=>{
  const count=state.sources.filter(s=>{
    if(['inspecting','transcribing','rendering','cancelling','analysing_music','automatic'].includes(s.state))return false;
    for(const e of s.exports||[]){if(['rendering','cancelling'].includes(e.state))return false;if(e.automatic&&e.automatic_decision==='pending'&&e.state==='ready')return false;}
    return (s.exports||[]).filter(e=>!e.review_archived_at&&e.state==='ready'&&e.automatic_decision!=='declined').length===0;
  }).length;
  if(!confirm(`Remove ${count} sent source${count===1?'':'s'} and their local files? Clips already in your Video Library stay saved.`))return;
  try{const r=await post('/api/studio/clear-sent');toast(`Removed ${r.removed} source${r.removed===1?'':'s'}.`);selected=null;await load();}catch(e){toast(e.message);}
});

const automaticPanel=el('section','studio-panel');
automaticPanel.append(el('h3','','Automatic'),el('p','hint','Use this source and its complete campaign brief to transcribe locally, select moments and render drafts. Accept or Decline each result below. Accepted drafts enter Video Library; nothing publishes. Visual humour, spoilers and audio quality still need your review.'));
const autoCount=el('select');for(const n of [1,3,5])autoCount.add(new Option(n+' clip'+(n>1?'s':''),String(n)));autoCount.value='5';autoCount.setAttribute('aria-label','Automatic clip count');
const autoStyle=el('select');autoStyle.add(new Option('Cycle caption styles for every clip','cycle'));autoStyle.id='automatic-caption-style';autoStyle.setAttribute('aria-label','Automatic caption style');
const autoVariant=el('select');autoVariant.add(new Option('Full frame · preserve scene','fit'));autoVariant.add(new Option('Full-screen crop · contextual zooms if allowed','crop'));autoVariant.setAttribute('aria-label','Automatic framing');
const autoStatus=el('p','hint');autoStatus.setAttribute('role','status');
const autoStart=button('Generate automatic clips',async()=>{autoStart.disabled=true;try{await post(`/api/studio/${selected}/automatic`,{count:Number(autoCount.value),caption_style:autoStyle.value,variant:autoVariant.value});toast('Automatic generation started locally. Completed drafts wait for your decision.');await load();}catch(e){toast(e.message);autoStart.disabled=false;}});
const autoCancel=button('Cancel automatic generation',async()=>{try{await post(`/api/studio/${selected}/automatic/cancel`);await load();}catch(e){toast(e.message);}});
automaticPanel.append(autoCount,autoStyle,autoVariant,autoStart,autoCancel,autoStatus,el('p','hint','Five clips per batch (fewer only if insufficient qualifying footage), one local task at a time. May take several minutes; 10-minute timeout per transcription/render. Keeps source audio; no outside songs or meme effects are added. Captions, zooms and framing respect saved campaign constraints. HDR-style processing and optical flow stay off. Keep Relay open.'));
approachLabel.after(automaticPanel);
function renderAutomaticPanel(source){
 autoStart.disabled=busy(source)||!source.campaign||!source.info;
 autoCancel.hidden=source.state!=='automatic';
 autoVariant.disabled=source.campaign?.layout==='fit';if(autoVariant.disabled)autoVariant.value='fit';
 const job=source.automatic_job;
 autoStatus.textContent=job?job.phase+' · '+job.completed+' draft(s) completed.':source.campaign?'Ready. Complete campaign rules are required; each generated clip awaits Accept or Decline.':'Attach a campaign and its rules above first.';
}
