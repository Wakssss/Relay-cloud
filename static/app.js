'use strict';
let model={clips:[],settings:{},accounts:{},setup:{}}, csrf='', editing=null, timer, activeFilter='all', searchQuery='';
const $=id=>document.getElementById(id);
let uploadTargets=new Set();
const labels={youtube:'YouTube Shorts',instagram:'Instagram Reels',tiktok:'TikTok'};
const states={scheduled:'Scheduled',complete:'Posting finished',manual_ready:'Manual pack ready',uploaded_private:'Uploaded · private',uploaded_unlisted:'Uploaded · unlisted',uploading:'Uploading',publishing:'Publishing',legacy_receipt:'Older receipt',preparing:'Preparing',ready:'Ready',blocked:'Connect to post',invalid:'Check video',submitting:'Submitting',processing:'Processing',uncertain:'Check receipt',partial:'Needs attention',published:'Published',failed:'Failed',not_connected:'Not connected',needs_tiktok_completion:'Finish in TikTok',awaiting_public_link:'Awaiting post link',pending:'Pending',queued:'Queued'};
function toast(message){$('toast').textContent=message;$('toast').hidden=false;clearTimeout(timer);timer=setTimeout(()=>$('toast').hidden=true,5000);}
function formatBytes(n){if(!Number.isFinite(n)||n<1024)return (n||0)+' B';const units=['KB','MB','GB','TB'];let v=n/1024,i=0;while(v>=1024&&i<units.length-1){v/=1024;i++;}return v.toFixed(v>=100?0:1)+' '+units[i];}
function formatSast(iso){return new Date(iso).toLocaleString('en-ZA',{timeZone:'Africa/Johannesburg'})+' SAST';}
function sastDayKey(iso){return new Date(iso).toLocaleDateString('en-CA',{timeZone:'Africa/Johannesburg'});}
function sastDayLabel(iso){
  const key=sastDayKey(iso),now=new Date(),today=sastDayKey(now.toISOString()),tomorrow=sastDayKey(new Date(now.getTime()+86400000).toISOString());
  if(key===today)return 'Today · '+new Date(iso).toLocaleDateString('en-ZA',{timeZone:'Africa/Johannesburg',weekday:'short',day:'numeric',month:'short'});
  if(key===tomorrow)return 'Tomorrow · '+new Date(iso).toLocaleDateString('en-ZA',{timeZone:'Africa/Johannesburg',weekday:'short',day:'numeric',month:'short'});
  return new Date(iso).toLocaleDateString('en-ZA',{timeZone:'Africa/Johannesburg',weekday:'short',day:'numeric',month:'short',year:'numeric'});
}
async function copyText(text){
  if(navigator.clipboard?.writeText){await navigator.clipboard.writeText(text);return;}
  const ta=document.createElement('textarea');ta.value=text;ta.style.position='fixed';ta.style.opacity='0';document.body.append(ta);ta.select();document.execCommand('copy');ta.remove();
}
async function loadStorage(){
  try{const u=await api('/api/storage');const el=$('storage-usage');if(el)el.textContent=`· Storage: ${formatBytes(u.total_bytes)} (Library ${formatBytes(u.library_bytes)} · Studio ${formatBytes(u.studio_bytes)}) · ${formatBytes(u.free_bytes)} free`;}catch{}
}
async function api(path,options={}){
  const headers=Object.assign({},options.headers);
  if(options.method && options.method!=='GET')headers['X-CSRF-Token']=csrf;
  const response=await fetch(path,{...options,headers});
  const data=await response.json();
  if(!response.ok)throw new Error(data.error||'Request failed.');
  return data;
}
function post(path,body){return api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});}
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;}
function button(text,action,cls=''){const b=el('button',cls,text);b.type='button';b.addEventListener('click',action);return b;}
async function load(){
  try{model=await api('/api/state');csrf=model.csrf;render();if(editing&&$('edit-dialog').open){const clip=model.clips.find(c=>c.id===editing);renderThumbnailOptions(clip);renderTitleOptions(clip);}}catch(error){toast(error.message);}
}
const BULK_REMOVABLE_STATES=new Set(['published','complete','failed','legacy_receipt','uploaded_private','uploaded_unlisted']);
const REMOVABLE_STATES=new Set([...BULK_REMOVABLE_STATES,'ready','blocked','invalid','manual_ready','partial','uncertain']);
const READY_STATES=new Set(['ready','manual_ready','preparing']);
const PUBLISHED_STATES=new Set(['published','complete','uploaded_private','uploaded_unlisted']);
const ATTENTION_STATES=new Set(['blocked','invalid','uncertain','partial','failed']);
function canAutoSchedule(c){return ['ready','blocked'].includes(c.state)&&c.platforms.length&&!Object.values(c.results||{}).some(r=>r.stage||!['ready','blocked'].includes(r.state));}
function matchesFilter(clip,filter){
  if(filter==='ready')return READY_STATES.has(clip.state);
  if(filter==='scheduled')return clip.state==='scheduled';
  if(filter==='published')return PUBLISHED_STATES.has(clip.state);
  if(filter==='attention')return ATTENTION_STATES.has(clip.state);
  return true;
}
function matchesSearch(clip,q){
  if(!q)return true;
  const hay=[clip.metadata?.youtube_title,clip.filename,(clip.metadata?.hashtags||[]).join(' '),clip.studio_provenance?.campaign?.name,clip.state].filter(Boolean).join(' ').toLowerCase();
  return hay.includes(q);
}
function render(){
  const clips=model.clips,s=model.settings;
  $('count-total').textContent=clips.length;
  $('library-count').textContent=clips.length;
  $('count-published').textContent=clips.filter(c=>['published','complete'].includes(c.state)).length;
  $('count-attention').textContent=clips.filter(c=>ATTENTION_STATES.has(c.state)).length;
  $('auto-status').textContent=s.auto&&s.armed?'On':'Off';
  $('auto-detail').textContent=s.auto&&s.armed?'YouTube & Instagram only':'Prepare before you publish';
  $('setup-notice').hidden=!!(s.armed&&(s.platforms||[]).every(p=>model.accounts[p]?.connected));
  $('empty').hidden=clips.length>0;
  $('library-toolbar').hidden=clips.length===0;
  const counts={all:clips.length,ready:clips.filter(c=>matchesFilter(c,'ready')).length,scheduled:clips.filter(c=>matchesFilter(c,'scheduled')).length,published:clips.filter(c=>matchesFilter(c,'published')).length,attention:clips.filter(c=>matchesFilter(c,'attention')).length};
  for(const [k,v] of Object.entries(counts)){const badge=document.querySelector(`[data-tab-count="${k}"]`);if(badge)badge.textContent=v;}
  const readyToSchedule=clips.filter(canAutoSchedule).length;
  $('schedule-all-ready').hidden=readyToSchedule===0;
  $('schedule-all-ready').textContent=`Schedule all ready (${readyToSchedule})`;
  const hasFinished=clips.some(c=>BULK_REMOVABLE_STATES.has(c.state));
  $('clear-finished').hidden=!hasFinished;
  const removableCount=clips.filter(c=>REMOVABLE_STATES.has(c.state)).length;
  $('clear-library').hidden=removableCount===0;
  $('clear-library').textContent=`Clear videos (${removableCount})`;
  const q=searchQuery.trim().toLowerCase();
  const visible=clips.filter(c=>matchesFilter(c,activeFilter)&&matchesSearch(c,q));
  if(activeFilter==='scheduled')visible.sort((a,b)=>String(a.scheduled_at||'').localeCompare(String(b.scheduled_at||'')));
  $('filter-empty').hidden=clips.length===0||visible.length>0;
  const library=$('library');library.replaceChildren();
  let lastScheduleDay='';
  for(const clip of visible){
    if(activeFilter==='scheduled'&&clip.scheduled_at){
      const dayKey=sastDayKey(clip.scheduled_at);
      if(dayKey!==lastScheduleDay){lastScheduleDay=dayKey;library.append(el('div','schedule-day-heading',sastDayLabel(clip.scheduled_at)));}
    }
    const card=el('article','card'),visual=el('div','card-cover');
    if(!['preparing','invalid'].includes(clip.state)){
      const img=el('img');const coverVer=`${clip.thumbnail_option_id||'manual'}-${clip.cover_time}-${clip.thumbnail_selection?.layout||''}-${(clip.metadata?.cover_text||'').slice(0,20)}`;img.src=`/api/clips/${clip.id}/cover?v=${encodeURIComponent(coverVer)}`;img.alt=clip.metadata.cover_text;img.loading='lazy';visual.append(img);
    }else visual.append(el('span','',clip.state==='preparing'?'Preparing your cover…':'Video needs attention'));
    visual.append(el('span','badge',states[clip.state]||clip.state));card.append(visual);
    const body=el('div','card-body');body.append(el('h3','',clip.metadata.youtube_title),el('p','',clip.filename),el('p','tags',clip.metadata.hashtags.map(t=>'#'+t).join(' ')));
    for(const platform of clip.platforms){
      const r=clip.results?.[platform],row=el('div','result');row.append(el('span','',labels[platform]));
      if(r?.url){const a=el('a','',states[r.state]||r.state);a.href=r.url;a.target='_blank';a.rel='noopener noreferrer';row.append(a);}
      else row.append(el('span','state',r?(states[r.state]||r.state):(['ready','blocked'].includes(clip.state)?'Not submitted':states[clip.state]||clip.state)));
      if(platform==='youtube'&&r?.video_id){const stLink=el('a','',r.state==='uploaded_unlisted'||r.state==='uploaded_private'?'Publish in Studio ↗':'YouTube Studio ↗');stLink.href=`https://studio.youtube.com/video/${encodeURIComponent(r.video_id)}/edit`;stLink.target='_blank';stLink.rel='noopener noreferrer';row.append(stLink);}
      body.append(row);if(r?.limit_check_after)body.append(el('p','hint','Provider limit: check again after '+new Date(r.limit_check_after).toLocaleString()+'. Existing upload is preserved.'));
      if(r?.warnings?.length){const d=el('details');d.append(el('summary','','Platform notes'));d.append(el('p','',Array.isArray(r.warnings)?r.warnings.join(' · '):String(r.warnings)));body.append(d);}
    }
    const manual=el('div','result');manual.append(el('span','','TikTok'),el('span','state','Manual download'));body.append(manual);
    if(clip.state==='scheduled'){
      body.append(el('p','hint','Scheduled: '+formatSast(clip.scheduled_at)));
      if(!s.armed)body.append(el('p','card-error','Schedule paused: enable live posting in Connections.'));
      else if(new Date(clip.scheduled_at)<=new Date())body.append(el('p','hint','Due now — waiting for Relay to submit.'));
    }
    const actions=el('div','card-actions');
    if(clip.studio_provenance?.campaign)actions.append(button('Campaign review',()=>openCampaignReview(clip)));
    if(!['preparing','invalid'].includes(clip.state))actions.append(button('Pre-post review',()=>openPrepostReview(clip)));
    if(['ready','blocked','scheduled'].includes(clip.state)&&clip.platforms.length&&!Object.values(clip.results||{}).some(r=>r.stage||!['ready','blocked'].includes(r.state))){
      actions.append(button(clip.state==='scheduled'?'Reschedule':'Schedule',()=>openSchedule(clip)));
      if(clip.state!=='scheduled')actions.append(button('Next slot',async()=>{try{const r=await post(`/api/clips/${clip.id}/schedule-next`);toast('Scheduled for '+formatSast(r.scheduled_at));await load();}catch(e){toast(e.message);}}));
      if(clip.state==='scheduled')actions.append(button('Cancel schedule',async()=>{try{await post(`/api/clips/${clip.id}/schedule`,{scheduled_at:null});toast('Schedule cancelled. Video kept in your library.');await load();}catch(e){toast(e.message);}}));
    }
    if(['ready','blocked','manual_ready'].includes(clip.state)){
      const bgm=clip.background_music;
      const igm=clip.instagram_audio?.enabled?clip.instagram_audio:null;
      const musicBlocked=clip.music_blocked_reason;
      const addMusicBtn=button(musicBlocked&&!bgm?'🎵 Add Music (blocked)':(bgm?`🎵 Music (${bgm.music_volume}%)`:'🎵 Add Music'),()=>openClipMusic(clip));
      if(musicBlocked&&!bgm){addMusicBtn.disabled=true;addMusicBtn.title='Overruled by campaign rules: '+musicBlocked;}
      const igLabel=musicBlocked&&!igm?'🎵 IG Sound (blocked)':(igm?`🎵 IG Sound (${igm.audio_volume}%)`:'🎵 IG Sound');
      const igBtn=button(igLabel,()=>openMusic(clip));
      if(musicBlocked&&!igm){igBtn.disabled=true;igBtn.title='Overruled by campaign rules: '+musicBlocked;}
      actions.append(addMusicBtn,igBtn,button('Auto thumbnail',async()=>{try{await post(`/api/clips/${clip.id}/auto-thumbnail`);toast('Finding a transcript-guided cover on this PC. Existing cover is kept as a previous version.');await load();}catch(e){toast(e.message);}}),button('Edit details',()=>edit(clip)));if(clip.platforms.length)actions.append(button('Publish',async()=>{try{await post(`/api/clips/${clip.id}/submit`);toast('Submission requested. Check the receipt for the result.');await load();}catch(e){toast(e.message);}},'primary'));
    }
    if(['processing','uncertain','submitting','partial'].includes(clip.state))actions.append(button('Continue / check status',async()=>{try{await post(`/api/clips/${clip.id}/refresh`);toast('Continuing the same saved upload or container.');}catch(e){toast(e.message);}}));
    if(!['preparing','invalid'].includes(clip.state)){actions.append(button('Copy TikTok caption',async()=>{try{const text=clip.metadata?.tiktok_title||'';if(!text)throw new Error('No TikTok caption saved.');await copyText(text);toast('TikTok caption copied to clipboard!');}catch(e){toast(e.message);}}));const a=el('a','','TikTok video (MP4) ↓');a.href=`/api/clips/${clip.id}/tiktok-video`;if(clip.studio_provenance?.campaign){a.addEventListener('click',async(ev)=>{ev.preventDefault();try{const rv=await fetch(`/api/clips/${clip.id}/campaign-review/tiktok`).then(r=>r.json());if(rv.required&&!rv.approved){toast('Complete Campaign review first, then click download again.');openCampaignReview(clip);return;}}catch(_){}window.location.href=a.href;});}actions.append(a);const caption=el('a','','TikTok caption (TXT) ↓');caption.href=`/api/clips/${clip.id}/tiktok-caption`;const cover=el('a','','Cover (JPG) ↓');cover.href=`/api/clips/${clip.id}/cover?download=1`;actions.append(caption,cover);const b=el('a','','Covers & captions');b.href=`/api/clips/${clip.id}/bundle`;actions.append(b);}
    if(REMOVABLE_STATES.has(clip.state)){actions.append(button('Remove',async()=>{if(!confirm('Remove this clip from your library? The record and local files will be deleted.'))return;try{await post(`/api/clips/${clip.id}/remove`);toast('Clip removed and local files deleted.');await load();loadStorage();}catch(e){toast(e.message);}}));}
    body.append(actions);
    const seenErrors=new Set();
    for(const r of Object.values(clip.results||{}))if(r.error&&!seenErrors.has(r.error)){seenErrors.add(r.error);body.append(el('p','card-error',r.error));}
    if(clip.prepost_review){
      const rv=clip.prepost_review;
      body.append(el('p','hint',`Audience check (${rv.mode}): ${rv.verdict} · ${rv.score}/10`));
    }
    if(clip.error&&!seenErrors.has(clip.error))body.append(el('p','card-error',clip.error));
    card.append(body);library.append(card);
  }
}
async function openPrepostReview(clip){
  const dialog=el('dialog'),box=el('div','card-body');dialog.append(box);document.body.append(dialog);
  dialog.style.width='min(760px, 95vw)';box.style.maxHeight='85vh';box.style.overflowY='auto';
  const close=button('Close',()=>dialog.close());dialog.addEventListener('close',()=>dialog.remove());
  box.append(el('h2','','Pre-post quality & audience review'),el('p','hint','Quick second pair of eyes before you publish. Local check runs offline on audio/rules; optional Gemini AI inspects actual video frames, captions & overlay.'));
  const video=el('video');video.controls=true;video.preload='metadata';video.src=`/api/clips/${clip.id}/video`;video.style.maxHeight='280px';video.style.maxWidth='100%';box.append(video);
  const controls=el('div','card-actions'),out=el('div');out.style.marginTop='14px';
  function paintReview(rv){
    out.replaceChildren();
    if(!rv){out.append(el('p','hint','Run a check above to score hook energy, pacing, overlay/captions, and campaign rules.'));return;}
    out.append(el('h3','',`${rv.verdict} · ${rv.score}/10 (${rv.mode})`));
    if(rv.hook_verdict)out.append(el('p','',`Hook (first 2s): ${rv.hook_verdict}`));
    if(rv.overlay_and_captions)out.append(el('p','hint',`Visuals / overlay: ${rv.overlay_and_captions}`));
    if(rv.energy_summary)out.append(el('p','hint',`Audio: ${rv.energy_summary}`));
    if(rv.strengths?.length){out.append(el('strong','','What works'));for(const s of rv.strengths)out.append(el('p','',`✓ ${s}`));}
    if(rv.issues?.length){out.append(el('strong','','Scroll-past risks / issues'));for(const i of rv.issues)out.append(el('p','card-error',`! ${i}`));}
    if(rv.tips?.length){out.append(el('strong','','Quick fixes'));for(const t of rv.tips)out.append(el('p','hint',`→ ${t}`));}
  }
  async function runReview(mode,btn){
    btn.disabled=true;out.replaceChildren(el('p','hint',mode==='ai'?'Sampling video frames and running Gemini AI audience review…':'Running local audio & rules check…'));
    try{const r=await post(`/api/clips/${clip.id}/review`,{mode});paintReview(r.review);await load();}
    catch(e){out.replaceChildren(el('p','card-error',e.message));}
    finally{btn.disabled=false;}
  }
  const localBtn=button('Run Local Check (Free · Offline)',()=>runReview('local',localBtn),'secondary');
  controls.append(localBtn);
  if(model.setup?.gemini_configured){
    const aiBtn=button('✨ Run AI Audience Review (Gemini)',()=>runReview('ai',aiBtn),'primary');
    controls.append(aiBtn);
  }
  box.append(controls,out,el('div','dialog-actions').appendChild(close).parentElement);
  paintReview(clip.prepost_review);
  dialog.showModal();
  if(!clip.prepost_review)runReview('local',localBtn);
}
async function openCampaignReview(clip){
  const dialog=el('dialog'),box=el('div','card-body');dialog.append(box);document.body.append(dialog);
  dialog.style.width='min(900px, 95vw)';box.style.maxHeight='85vh';box.style.overflowY='auto';
  const close=button('Close',()=>dialog.close());dialog.addEventListener('close',()=>dialog.remove());
  box.append(el('h2','','Review the complete campaign'),el('p','hint','Checks decode the whole export and read saved rules. They cannot determine spoilers, originality or platform recommendation eligibility. Watch the full clip before confirming.'));
  const video=el('video');video.controls=true;video.preload='metadata';video.src=`/api/clips/${clip.id}/video`;video.style.maxHeight='320px';video.style.maxWidth='100%';box.append(video);
  const select=el('select');for(const p of [...new Set([...clip.platforms,'tiktok'])]){const option=el('option','',labels[p]);option.value=p;select.append(option);}box.append(select);
  const content=el('div');box.append(content,close);dialog.showModal();
  async function refresh(){content.replaceChildren(el('p','','Checking full file and current rules…'));try{
    const p=select.value,r=await api(`/api/clips/${clip.id}/campaign-review/${p}`);content.replaceChildren();
    const rules=el('details'),wording=el('pre','',r.campaign.rules.join('\n'));wording.style.whiteSpace='pre-wrap';rules.append(el('summary','','All saved campaign rules'),wording);content.append(rules);
    for(const url of r.campaign.rule_sources||[]){const a=el('a','','Open source document');a.href=url;a.target='_blank';a.rel='noopener noreferrer';content.append(a);}
    for(const message of r.errors)content.append(el('p','card-error',message));
    if(r.errors.length){content.append(el('p','hint','Fix these items, then open this review again. Saved rules are under Campaigns; captions are under Edit details.'));return;}
    const inputs={};for(const item of r.review_items){const label=el('label'),check=el('input');check.type='checkbox';check.checked=r.approved;inputs[item.id]=check;label.style.display='block';label.append(check,document.createTextNode(' '+item.text));content.append(label);}
    const note=el('p','hint',r.approved?'Reviewed for this exact file, details, destination and rule revision.':'Review is required before posting.');
    const saveAllBtn=button('Approve all platforms',async()=>{
      saveAllBtn.disabled=true;
      try{
        for(const target of [...new Set([...clip.platforms,'tiktok'])]){
          const rev=await api(`/api/clips/${clip.id}/campaign-review/${target}`);
          if(rev.errors?.length)throw new Error(labels[target]+': '+rev.errors.join(' '));
          const allTrue=Object.fromEntries((rev.review_items||[]).map(i=>[i.id,true]));
          await post(`/api/clips/${clip.id}/campaign-review/${target}`,{key:rev.key,checks:allTrue});
        }
        for(const c of Object.values(inputs))c.checked=true;
        note.textContent='Approved for all platforms. Nothing was posted.';
        toast('Campaign review saved for all platforms.');
        await load();
      }catch(e){note.textContent=e.message;}finally{saveAllBtn.disabled=false;}
    },'primary');
    const saveRow=el('div','card-actions');
    saveRow.append(button('Save for '+labels[p],async()=>{try{await post(`/api/clips/${clip.id}/campaign-review/${p}`,{key:r.key,checks:Object.fromEntries(Object.entries(inputs).map(([id,c])=>[id,c.checked]))});note.textContent='Review saved. Nothing was posted.';await load();}catch(e){note.textContent=e.message;}}),saveAllBtn);
    content.append(saveRow,note);
  }catch(e){content.replaceChildren(el('p','card-error',e.message));}}
  select.onchange=refresh;await refresh();
}
function renderUploadAccounts(){
  const container=$('upload-accounts');container.replaceChildren();
  for(const platform of ['youtube','instagram']){
    const account=model.accounts[platform]||{};
    const name=account.connected?(account.username?'@'+account.username:account.name):'Not connected';
    const selected=uploadTargets.has(platform);
    const b=button(labels[platform]+' · '+name,()=>{
      if(uploadTargets.has(platform))uploadTargets.delete(platform);else uploadTargets.add(platform);
      renderUploadAccounts();updateTiming();
    },selected?'primary':'secondary');
    b.dataset.platform=platform;b.setAttribute('aria-pressed',String(selected));container.append(b);
  }
}
function openUpload(){
  uploadTargets=new Set(model.settings.platforms||[]);renderUploadAccounts();
  const live=model.settings.auto&&model.settings.armed;
  $('upload-mode').textContent=live?'Automatic posting is ON. Adding this video posts to your selected YouTube/Instagram accounts. TikTok stays manual.':'Prepares locally. Use Publish when your connection is ready.';
  $('upload-submit').textContent=live?'Add & publish automatically ↗':'Prepare video ↗';
  const visSel=$('upload-form')?.elements?.visibility;
  if(visSel)visSel.value=model.settings.youtube_unlisted_for_studio?'unlisted':'public';
  $('upload-error').textContent='';updateTiming();$('upload-dialog').showModal();
}
function updateSchedulePresetNote(presetId){
  const presets=model.setup.schedule_presets||[];
  const found=presets.find(p=>p.id===presetId);
  $('schedule-preset-note').textContent=found?found.note:'Custom SAST slots. Tip: 17:00–22:00 SAST hits peak Europe evening + USA daytime/after-school, and 01:00 SAST hits USA prime evening.';
}
function openSettings(){
  const s=model.settings;$('armed').checked=!!s.armed;$('auto').checked=!!s.auto;
  const presets=model.setup.schedule_presets||[];
  const presetEl=$('schedule-preset');
  presetEl.replaceChildren(...presets.map(p=>{const o=el('option','',p.label);o.value=p.id;return o;}),(()=>{const o=el('option','','Custom times');o.value='custom';return o;})());
  const slots=s.schedule_slots||['17:00','19:30','22:00'];
  $('schedule-slots').value=slots.join(', ');
  const activePreset=s.schedule_preset||(presets.find(p=>p.slots.join(',')===slots.join(','))?.id)||'custom';
  presetEl.value=presets.some(p=>p.id===activePreset)?activePreset:'custom';
  updateSchedulePresetNote(presetEl.value);
  $('inbox-enabled').checked=s.inbox_enabled!==false;
  $('instagram-auto-audio').checked=s.instagram_auto_trending_audio!==false;
  $('youtube-unlisted-studio').checked=!!s.youtube_unlisted_for_studio;
  $('inbox-path-text').textContent=model.setup.inbox_path?`Drop MP4s in: ${model.setup.inbox_path}`:'Drop finished MP4 files here to import automatically as ready drafts.';
  for(const p of ['youtube','instagram']){
    const a=model.accounts[p]||{};$(p+'-account').textContent=a.needs_reconnect?'Reconnect '+a.name+': '+a.connection_note:(a.connected?'Connected: '+a.name+' ('+a.id+')':'Not connected');
    $('disconnect-'+p).hidden=!a.connected;
  }
  $('google-config-status').textContent=model.setup.youtube_configured?'Google app configuration saved.':'No Google app configured yet.';
  $('gemini-config-status').textContent=model.setup.gemini_configured?`Gemini API key saved (${model.setup.gemini_model||'gemini-2.5-flash'}). Optional AI buttons are enabled.`:'Not configured — Relay uses its built-in local engine.';
  $('gemini-api-key').value='';
  $('gemini-model').value=model.setup.gemini_model||'gemini-2.5-flash';
  $('test-gemini-config').hidden=!model.setup.gemini_configured;
  $('clear-gemini-config').hidden=!model.setup.gemini_configured;
  $('meta-app-id').value=model.setup.meta_app_id||'';$('meta-app-secret').value='';
  $('meta-config-id').value=model.setup.meta_config_id||'';$('meta-version').value=model.setup.meta_version||'v27.0';
  const choices=model.setup.instagram_choices||[];
  $('instagram-choice').replaceChildren(...choices.map(a=>{const o=el('option','',a.name+' ('+a.id+')');o.value=a.id;return o;}));
  $('instagram-choice-label').hidden=choices.length<2;$('choose-instagram').hidden=choices.length<2;
  for(const box of document.querySelectorAll('[name=platform]'))box.checked=(s.platforms||[]).includes(box.value);
  $('settings-error').textContent='';$('settings-dialog').showModal();
}
let thumbnailOptionsSignature='',titleOptionsSignature='';
function captionWithTitle(value,title){
  const cleanTitle=title.replace(/(?<!\w)#[\p{L}\p{N}_]+/gu,'').trim();
  const tags=[];const seen=new Set();
  for(const t of (value.match(/#[\p{L}\p{N}_]+/gu)||[])){const low=t.toLowerCase();if(!seen.has(low)){seen.add(low);tags.push(low);}}
  const extraLines=value.split('\n').slice(1).map(l=>l.replace(/(?<!\w)#[\p{L}\p{N}_]+/gu,'').trim()).filter(Boolean);
  const firstLine=cleanTitle+(tags.length?' '+tags.join(' '):'');
  return extraLines.length?firstLine+'\n\n'+extraLines.join('\n'):firstLine;
}
function renderTitleOptions(clip){
  if(!clip)return;
  const signature=clip.id+JSON.stringify(clip.title_options||[])+clip.state;if(signature===titleOptionsSignature)return;titleOptionsSignature=signature;
  const container=$('title-options');container.replaceChildren();
  for(const [i,option] of (clip.title_options||[]).entries()){
    const b=button((i+1)+'. '+option.title,()=>{const form=$('edit-form');form.elements.youtube_title.value=option.title;
      if(!$('plain-cover').checked){form.elements.cover_text.value=option.title.split('|')[0].trim().split(/\s+/).slice(0,7).join(' ').slice(0,58);}
      if($('title-caption-openings').checked)for(const field of ['instagram_title','tiktok_title']){form.elements[field].value=captionWithTitle(form.elements[field].value,option.title);}
      for(const child of container.children)child.setAttribute('aria-pressed',String(child===b));},'title-option');
    b.title=option.basis+(option.source_time!==null?' · '+option.source_time.toFixed(1)+'s':'');b.setAttribute('aria-pressed',String($('edit-form').elements.youtube_title.value===option.title));container.append(b);
  }
  $('generate-titles').disabled=clip.state==='preparing';
  $('generate-ai-titles').hidden=!model.setup?.gemini_configured;
  $('generate-ai-titles').disabled=clip.state==='preparing';
  $('title-options-note').textContent=clip.state==='preparing'?'Preparing suggestions on this PC…':'Transcript/description-based drafts. Review wording before saving. Choosing a title preserves the hashtags below your captions.';
}
$('generate-titles').addEventListener('click',async()=>{try{$('generate-titles').disabled=true;await post(`/api/clips/${editing}/title-options`);await load();}catch(e){$('edit-error').textContent=e.message;$('generate-titles').disabled=false;}});
$('generate-ai-titles').addEventListener('click',async()=>{
  const b=$('generate-ai-titles');b.disabled=true;$('edit-error').textContent='';
  try{
    const r=await post(`/api/clips/${editing}/ai-titles`);
    const form=$('edit-form');
    if(r.youtube_description)form.elements.youtube_description.value=r.youtube_description;
    if(r.instagram_title)form.elements.instagram_title.value=r.instagram_title;
    if(r.tiktok_title)form.elements.tiktok_title.value=r.tiktok_title;
    titleOptionsSignature='';
    await load();
    toast('Gemini AI titles & captions ready. Review before saving.');
  }catch(e){$('edit-error').textContent=e.message;}finally{b.disabled=false;}
});
function renderThumbnailOptions(clip){
  if(!clip)return;
  const signature=clip.id+JSON.stringify(clip.thumbnail_options||[])+clip.state;
  if(signature===thumbnailOptionsSignature)return;thumbnailOptionsSignature=signature;
  const container=$('thumbnail-options');container.replaceChildren();
  const options=clip.thumbnail_options||[];
  for(const [i,option] of options.entries()){
    const b=button('',()=>{const form=$('edit-form');form.elements.thumbnail_option.value=option.id;form.elements.cover_time.value=option.time;form.elements.cover_text.value=option.text;$('edit-cover').src=`/api/clips/${clip.id}/thumbnail-options/${option.id}`;for(const child of container.children)child.setAttribute('aria-pressed',String(child===b));},'thumbnail-option');
    b.setAttribute('aria-pressed',String($('edit-form').elements.thumbnail_option.value===option.id));
    const styleNames={red_pill:' · Red Pill',seam_bold:' · Seam Bold',neon_pop:' · Neon Pop',blur_header:' · Blur Header',clean_split:' · Clean Split',split:' · Split',card:' · Streamer'};
    const img=el('img');img.src=`/api/clips/${clip.id}/thumbnail-options/${option.id}`;img.alt='Thumbnail '+(i+1);const tag=styleNames[option.layout]||'';b.append(img,el('span','',`Option ${i+1}${option.recommended?' · Suggested':''}${tag} · ${option.time.toFixed(1)}s`));container.append(b);
  }
  $('thumbnail-options-note').textContent=clip.state==='preparing'?'Preparing suggestions on this PC…':options.length?'Choose a thumbnail, then save. Your selection stays in this clip.':'Generate 3–5 thumbnail options for this clip.';
  if(clip.state!=='preparing'&&editing===clip.id&&options.length){
    const rec=options.find(o=>o.id===clip.thumbnail_option_id)||options[0];
    if(rec){$('edit-cover').src=`/api/clips/${clip.id}/cover?v=${encodeURIComponent((clip.thumbnail_option_id||rec.id)+'-'+clip.cover_time)}`;$('edit-form').elements.thumbnail_option.value=rec.id;$('edit-form').elements.cover_time.value=rec.time;}
  }
  if(!options.length&&clip.state!=='preparing')container.append(button('Generate thumbnail options',async()=>{try{await post(`/api/clips/${clip.id}/auto-thumbnail`);await load();}catch(e){$('edit-error').textContent=e.message;}}));
  $('edit-form').querySelector('[type=submit]').disabled=clip.state==='preparing';
}
function edit(clip){
  editing=clip.id;thumbnailOptionsSignature='';titleOptionsSignature='';const form=$('edit-form');form.elements.thumbnail_option.value=clip.thumbnail_option_id||'';
  for(const field of ['youtube_title','youtube_description','instagram_title','tiktok_title','cover_text'])form.elements[field].value=clip.metadata[field];
  $('plain-cover').checked=Boolean(clip.thumbnail_selection&&clip.thumbnail_selection.plain);
  form.elements.instagram_cover_url.value=clip.instagram_cover_url||'';
  form.elements.visibility.value=clip.visibility||'public';form.elements.made_for_kids.value=String(clip.made_for_kids===true);for(const field of ['ai_generated','paid_promotion','own_brand'])form.elements[field].checked=clip[field]===true;
  form.elements.cover_time.value=clip.cover_time;form.elements.cover_time.max=clip.info.duration-.1;
  $('edit-cover').src=`/api/clips/${clip.id}/cover?v=${Date.now()}`;$('edit-error').textContent='';$('edit-dialog').showModal();renderThumbnailOptions(clip);renderTitleOptions(clip);if(!(clip.title_options||[]).length&&(clip.thumbnail_options||[]).length){post(`/api/clips/${clip.id}/title-options`).then(load).catch(e=>{$('edit-error').textContent=e.message;});}if(!(clip.thumbnail_options||[]).length){form.querySelector('[type=submit]').disabled=true;post(`/api/clips/${clip.id}/auto-thumbnail`).then(load).catch(e=>{$('edit-error').textContent=e.message;form.querySelector('[type=submit]').disabled=false;});}
}
$('edit-form').elements.cover_time.addEventListener('input',()=>{$('edit-form').elements.thumbnail_option.value='';for(const b of $('thumbnail-options').children)b.setAttribute('aria-pressed','false');});
$('plain-cover').addEventListener('change',()=>{$('edit-form').elements.thumbnail_option.value='';for(const b of $('thumbnail-options').children)b.setAttribute('aria-pressed','false');});
$('refresh-thumbnails').addEventListener('click',async()=>{
  if(!editing)return;
  const b=$('refresh-thumbnails');b.disabled=true;$('edit-error').textContent='';
  try{await post(`/api/clips/${editing}/auto-thumbnail`,{plain:$('plain-cover').checked,reset:true});thumbnailOptionsSignature='';await load();}
  catch(e){$('edit-error').textContent=e.message;}finally{b.disabled=false;}
});
for(const id of ['new-post','empty-add'])$(id).addEventListener('click',openUpload);
for(const id of ['nav-settings','setup-button'])$(id).addEventListener('click',openSettings);
for(const b of document.querySelectorAll('[data-close]'))b.addEventListener('click',()=>$(b.dataset.close).close());
$('video-file').addEventListener('change',()=>{$('filename').textContent=$('video-file').files[0]?.name||'Choose an MP4 or drop it here';});
$('dropzone').addEventListener('dragover',e=>e.preventDefault());
$('dropzone').addEventListener('drop',e=>{e.preventDefault();if(e.dataTransfer.files.length){$('video-file').files=e.dataTransfer.files;$('video-file').dispatchEvent(new Event('change'));}});
$('upload-form').addEventListener('submit',async e=>{
  e.preventDefault();const b=$('upload-submit');b.disabled=true;$('upload-error').textContent='';
  try{const formData=new FormData(e.target);formData.set('platforms',JSON.stringify([...uploadTargets]));
    if($('post-timing').value==='schedule'){
      if(!uploadTargets.size)throw new Error('Select an account for scheduled posting, or change When to post to prepare manual packs.');
      const when=scheduleDate($('upload-schedule-time').value);
      if(!Number.isFinite(when.getTime())||when<=new Date())throw new Error('Choose a future posting date and time.');
      formData.set('scheduled_at',when.toISOString());
    }
    await api('/api/clips',{method:'POST',body:formData});$('upload-dialog').close();e.target.reset();$('filename').textContent='Choose an MP4 or drop it here';toast('Video added. Preparing the cover and post details.');await load();}
  catch(error){$('upload-error').textContent=error.message;}finally{b.disabled=false;}
});
$('schedule-preset').addEventListener('change',()=>{
  const id=$('schedule-preset').value;
  const found=(model.setup.schedule_presets||[]).find(p=>p.id===id);
  if(found)$('schedule-slots').value=found.slots.join(', ');
  updateSchedulePresetNote(id);
});
$('schedule-slots').addEventListener('input',()=>{
  const typed=$('schedule-slots').value.split(',').map(x=>x.trim()).filter(Boolean).sort().join(',');
  const found=(model.setup.schedule_presets||[]).find(p=>[...p.slots].sort().join(',')===typed);
  $('schedule-preset').value=found?found.id:'custom';
  updateSchedulePresetNote($('schedule-preset').value);
});
$('settings-form').addEventListener('submit',async e=>{
  e.preventDefault();const b=e.submitter;b.disabled=true;$('settings-error').textContent='';
  try{await post('/api/settings',{armed:$('armed').checked,auto:$('auto').checked,platforms:[...document.querySelectorAll('[name=platform]:checked')].map(b=>b.value),schedule_preset:$('schedule-preset').value,schedule_slots:$('schedule-slots').value,inbox_enabled:$('inbox-enabled').checked,instagram_auto_trending_audio:$('instagram-auto-audio').checked,youtube_unlisted_for_studio:$('youtube-unlisted-studio').checked});toast('Automation & schedule settings saved.');await load();$('settings-dialog').close();}
  catch(error){$('settings-error').textContent=error.message;}finally{b.disabled=false;}
});
$('test-connection').addEventListener('click',async()=>{
  const b=$('test-connection');b.disabled=true;$('settings-error').textContent='';
  try{const response=await post('/api/connections/test');$('connection-result').hidden=false;$('connection-result').textContent=Object.entries(response.results).map(([p,result])=>labels[p]+': '+result).join('\n');toast('Connection checks finished.');}
  catch(error){$('settings-error').textContent=error.message;}finally{b.disabled=false;}
});
$('google-file').addEventListener('change',async()=>{
  const file=$('google-file').files[0];if(file)$('google-client-json').value=await file.text();
});
$('save-app-config').addEventListener('click',async()=>{
  const b=$('save-app-config');b.disabled=true;$('settings-error').textContent='';
  try{await post('/api/connections/config',{google_client_json:$('google-client-json').value,meta_app_id:$('meta-app-id').value,meta_app_secret:$('meta-app-secret').value,meta_config_id:$('meta-config-id').value,meta_version:$('meta-version').value});$('google-client-json').value='';$('google-file').value='';$('meta-app-secret').value='';await load();toast('Developer settings saved. You can now connect your accounts.');}
  catch(e){$('settings-error').textContent=e.message;}finally{b.disabled=false;}
});
$('save-gemini-config').addEventListener('click',async()=>{
  const b=$('save-gemini-config');b.disabled=true;$('settings-error').textContent='';
  try{await post('/api/ai/config',{provider:'gemini',api_key:$('gemini-api-key').value,model:$('gemini-model').value});$('gemini-api-key').value='';await load();$('settings-dialog').close();openSettings();toast('Gemini API key saved in local encrypted vault.');}
  catch(e){$('settings-error').textContent=e.message;}finally{b.disabled=false;}
});
$('test-gemini-config').addEventListener('click',async()=>{
  const b=$('test-gemini-config');b.disabled=true;$('settings-error').textContent='';
  try{const r=await post('/api/ai/test',{provider:'gemini'});toast(`Gemini connected (${r.gemini_model||r.model||r.groq_model||'ok'}).`);}
  catch(e){$('settings-error').textContent=e.message;}finally{b.disabled=false;}
});
$('clear-gemini-config').addEventListener('click',async()=>{
  const b=$('clear-gemini-config');b.disabled=true;$('settings-error').textContent='';
  try{await post('/api/ai/config',{provider:'gemini',clear:true});await load();$('settings-dialog').close();openSettings();toast('Gemini API key removed. Relay continues using its local engine.');}
  catch(e){$('settings-error').textContent=e.message;}finally{b.disabled=false;}
});
for(const platform of ['youtube','instagram']){
  $('connect-'+platform).addEventListener('click',async()=>{try{const result=await post('/api/connections/'+platform+'/start');location.assign(result.url);}catch(e){$('settings-error').textContent=e.message;}});
  $('disconnect-'+platform).addEventListener('click',async()=>{try{await post('/api/connections/'+platform+'/disconnect');await load();$('settings-dialog').close();openSettings();toast('Local connection removed. You can also revoke Relay in your platform account settings.');}catch(e){$('settings-error').textContent=e.message;}});
}
$('choose-instagram').addEventListener('click',async()=>{try{await post('/api/connections/instagram/select',{id:$('instagram-choice').value});await load();$('settings-dialog').close();openSettings();}catch(e){$('settings-error').textContent=e.message;}});
$('edit-form').addEventListener('submit',async e=>{
  e.preventDefault();const b=e.submitter;b.disabled=true;
  try{const body=Object.fromEntries(new FormData(e.target));for(const field of ['ai_generated','paid_promotion','own_brand','plain_cover'])body[field]=e.target.elements[field].checked;await post(`/api/clips/${editing}/edit`,body);$('edit-dialog').close();toast('Post details and cover updated.');await load();}
  catch(error){$('edit-error').textContent=error.message;}finally{b.disabled=false;}
});
let scheduling=null;
function localDateInput(date){return new Date(date.getTime()+120*60000).toISOString().slice(0,16);}
function scheduleDate(value){return value?new Date(value+':00+02:00'):new Date(NaN);}
for(const shortcut of document.querySelectorAll('[data-schedule-target]')){
  shortcut.addEventListener('click',()=>{
    const input=$(shortcut.dataset.scheduleTarget);
    const todaySast=localDateInput(new Date()).slice(0,10);
    let date=input.value?input.value.slice(0,10):todaySast;
    let candidate=date+'T'+shortcut.dataset.time;
    if(date===todaySast&&scheduleDate(candidate)<=new Date()){
      const tomorrow=new Date(Date.now()+86400000);
      date=localDateInput(tomorrow).slice(0,10);
      candidate=date+'T'+shortcut.dataset.time;
    }
    input.value=candidate;
    input.dispatchEvent(new Event('change',{bubbles:true}));
  });
}
function openSchedule(clip){
  scheduling=clip.id;$('schedule-time').value=localDateInput(clip.scheduled_at?new Date(clip.scheduled_at):new Date(Date.now()+3600000));
  const preset=(model.setup.schedule_presets||[]).find(p=>p.id===model.settings.schedule_preset);
  $('schedule-zone').textContent='South African time (SAST, UTC+2)'+(preset?' · Active plan: '+preset.label:'');
  $('schedule-error').textContent='';$('schedule-dialog').showModal();
}
let musicClipId=null,igTrendingTracks=[];
function syncIgAudioUi(){
  const on=$('ig-audio-enabled').checked;
  const mode=$('ig-audio-mode').value;
  $('ig-audio-controls').style.opacity=on?'1':'0.55';
  $('ig-audio-picker').hidden=!(on&&mode==='selected');
  const selId=$('ig-audio-select').value;
  const found=igTrendingTracks.find(t=>t.audio_id===selId);
  const link=$('ig-audio-preview-link');
  if(found?.preview_url){link.href=found.preview_url;link.hidden=false;}else{link.hidden=true;}
}
async function loadIgTrendingSounds(selectId){
  const btn=$('ig-audio-load-btn');btn.disabled=true;$('music-error').textContent='';
  try{
    const type=$('ig-audio-type').value;
    const q=$('ig-audio-search').value.trim();
    const res=await api('/api/instagram/trending-audio?'+new URLSearchParams({audio_type:type,q}));
    igTrendingTracks=res.tracks||[];
    const sel=$('ig-audio-select');
    sel.replaceChildren(...igTrendingTracks.map(t=>{
      const sec=t.duration_in_ms?Math.round(t.duration_in_ms/1000)+'s':'';
      const o=el('option','',`${t.title}${t.display_artist?' — '+t.display_artist:''}${sec?' ('+sec+')':''}`);
      o.value=t.audio_id;return o;
    }));
    if(!igTrendingTracks.length){sel.append(el('option','','No Instagram sounds returned'));}
    else if(selectId&&igTrendingTracks.some(t=>t.audio_id===selectId)){sel.value=selectId;}
    syncIgAudioUi();
  }catch(e){$('music-error').textContent=e.message;}finally{btn.disabled=false;}
}
async function openMusic(clip){
  musicClipId=clip.id;
  const igm=clip.instagram_audio;
  const blocked=!!clip.music_blocked_reason;
  const autoDefault=!blocked&&model.settings.instagram_auto_trending_audio!==false&&igm===undefined;
  const igOn=igm?!!igm.enabled:autoDefault;
  $('ig-audio-enabled').checked=igOn;
  $('ig-audio-enabled').disabled=blocked&&!igOn;
  $('ig-audio-mode').value=igm?.mode||'auto_trending';
  $('ig-audio-type').value=igm?.audio_type||'music';
  $('ig-vid-vol').value=igm?.video_volume??100;
  $('ig-vid-vol-label').textContent=$('ig-vid-vol').value+'%';
  $('ig-aud-vol').value=igm?.audio_volume??20;
  $('ig-aud-vol-label').textContent=$('ig-aud-vol').value+'%';
  $('ig-audio-save-btn').disabled=blocked&&!igOn;
  syncIgAudioUi();
  if(igOn&&$('ig-audio-mode').value==='selected')loadIgTrendingSounds(igm?.audio_id);
  $('music-clip-name').textContent=(clip.metadata?.youtube_title||clip.filename)+(igOn?` · IG API: ${igm?.title||'Auto trending'} (Clip ${$('ig-vid-vol').value}% / Sound ${$('ig-aud-vol').value}%)`:' · Instagram trending sound off');
  $('music-error').textContent=blocked?('Overruled by campaign rules: '+clip.music_blocked_reason+(igOn?' — uncheck and save to comply.':'')):'';
  $('music-dialog').showModal();
}
$('ig-audio-enabled').addEventListener('change',syncIgAudioUi);
$('ig-audio-mode').addEventListener('change',()=>{syncIgAudioUi();if($('ig-audio-mode').value==='selected'&&!igTrendingTracks.length)loadIgTrendingSounds();});
$('ig-audio-type').addEventListener('change',()=>{if($('ig-audio-mode').value==='selected')loadIgTrendingSounds();});
$('ig-audio-select').addEventListener('change',syncIgAudioUi);
$('ig-audio-load-btn').addEventListener('click',()=>loadIgTrendingSounds());
$('ig-vid-vol').addEventListener('input',()=>{$('ig-vid-vol-label').textContent=$('ig-vid-vol').value+'%';});
$('ig-aud-vol').addEventListener('input',()=>{$('ig-aud-vol-label').textContent=$('ig-aud-vol').value+'%';});
for(const btn of document.querySelectorAll('[data-ig-vol-preset]')){
  btn.addEventListener('click',()=>{$('ig-aud-vol').value=btn.dataset.igVolPreset;$('ig-aud-vol-label').textContent=btn.dataset.igVolPreset+'%';});
}
$('music-form').addEventListener('submit',async e=>{
  e.preventDefault();if(!musicClipId)return;
  const b=$('ig-audio-save-btn');b.disabled=true;$('music-error').textContent='';
  try{
    const enabled=$('ig-audio-enabled').checked;
    const mode=$('ig-audio-mode').value;
    const selId=$('ig-audio-select').value;
    const found=igTrendingTracks.find(t=>t.audio_id===selId);
    const res=await post(`/api/clips/${musicClipId}/instagram-audio`,{
      enabled,
      mode,
      audio_type:$('ig-audio-type').value,
      audio_id:mode==='selected'?selId:'',
      title:mode==='selected'?(found?.title||''):'',
      display_artist:mode==='selected'?(found?.display_artist||''):'',
      preview_url:mode==='selected'?(found?.preview_url||''):'',
      video_volume:Number($('ig-vid-vol').value),
      audio_volume:Number($('ig-aud-vol').value),
    });
    const cfg=res.instagram_audio;
    $('music-dialog').close();
    toast(cfg?.enabled?`Instagram API sound saved (${cfg.title||'Auto trending'} · ${cfg.audio_volume}% sound / ${cfg.video_volume}% clip).`:'Instagram trending sound turned off for this clip.');
    await load();
  }catch(err){$('music-error').textContent=err.message;}finally{b.disabled=false;}
});
function updateTiming(){
  const scheduled=$('post-timing').value==='schedule';
  $('upload-schedule-label').hidden=!scheduled;$('upload-schedule-time').required=scheduled;
  if(!uploadTargets.size){$('upload-mode').textContent='No accounts selected. Prepares manual download packs only.';$('upload-submit').textContent='Prepare download packs';}
  else if(scheduled){$('upload-mode').textContent='Prepares now; publishes at your chosen time while Relay is running and live posting is enabled.';$('upload-submit').textContent='Prepare & schedule';}
  else{const live=model.settings.auto&&model.settings.armed;$('upload-mode').textContent=live?'Automatic posting is ON. This video posts after preparation.':'Prepares locally. Use Publish or Schedule when ready.';$('upload-submit').textContent=live?'Add & publish automatically':'Prepare video';}
}
$('post-timing').addEventListener('change',updateTiming);
$('schedule-form').addEventListener('submit',async e=>{
  e.preventDefault();const b=e.submitter;b.disabled=true;
  try{const when=scheduleDate($('schedule-time').value);if(!Number.isFinite(when.getTime())||when<=new Date())throw new Error('Choose a future posting date and time.');
    await post(`/api/clips/${scheduling}/schedule`,{scheduled_at:when.toISOString()});$('schedule-dialog').close();toast('Schedule saved.');await load();
  }catch(error){$('schedule-error').textContent=error.message;}finally{b.disabled=false;}
});
$('clear-finished').addEventListener('click',async()=>{
  const count=model.clips.filter(c=>BULK_REMOVABLE_STATES.has(c.state)).length;
  if(!confirm(`Remove all ${count} finished clip${count===1?'':'s'} and their local files from your library? This cannot be undone.`))return;
  try{const r=await post('/api/clips/clear-finished');toast(`Removed ${r.removed} clip${r.removed===1?'':'s'} and freed local files.`);await load();loadStorage();}catch(e){toast(e.message);}
});
$('clear-library').addEventListener('click',async()=>{
  const count=model.clips.filter(c=>REMOVABLE_STATES.has(c.state)).length;
  if(!confirm(`Clear ${count} video${count===1?'':'s'} from your library and delete their local files? Active uploads and scheduled posts stay untouched.`))return;
  try{const r=await post('/api/clips/clear-all');toast(`Cleared ${r.removed} video${r.removed===1?'':'s'} from your library.`);await load();loadStorage();}catch(e){toast(e.message);}
});
$('schedule-all-ready').addEventListener('click',async()=>{
  const count=model.clips.filter(canAutoSchedule).length;
  const slotsLabel=(model.settings.schedule_slots||['17:00','19:30','22:00']).join(' / ');
  if(!confirm(`Auto-schedule ${count} ready clip${count===1?'':'s'} into the next open ${slotsLabel} SAST slots?`))return;
  try{const r=await post('/api/clips/schedule-all-ready');toast(`Scheduled ${r.scheduled} clip${r.scheduled===1?'':'s'} into open Tier-1 SAST slots.`);await load();}catch(e){toast(e.message);}
});
let offloadedTracks=[],clipMusicId=null;
async function loadOffloadedTracks(selectId){
  const res=await api('/api/music-library');
  offloadedTracks=res.tracks||[];
  const list=$('music-library-list');
  list.replaceChildren();
  if(!offloadedTracks.length){
    list.append(el('p','hint','No music offloaded yet. Drop MP3, WAV, or M4A files above to build your Relay music library.'));
  }else{
    for(const t of offloadedTracks){
      const row=el('div','result');row.style.flexDirection='column';row.style.alignItems='stretch';row.style.gap='6px';row.style.padding='10px';row.style.border='1px solid var(--line)';row.style.borderRadius='8px';
      const top=el('div');top.style.display='flex';top.style.justifyContent='space-between';top.style.alignItems='center';top.style.gap='8px';
      top.append(el('strong','',`${t.title} (${Math.round(t.duration||0)}s)`));
      const del=button('Delete',async()=>{if(!confirm(`Delete "${t.title}" from Relay's music library?`))return;try{await post(`/api/music-library/${encodeURIComponent(t.id)}/delete`);await loadOffloadedTracks();toast('Track deleted.');}catch(e){$('music-library-error').textContent=e.message;}},'text-button');
      top.append(del);
      const audio=el('audio');audio.controls=true;audio.preload='none';audio.src=`/api/music-library/${encodeURIComponent(t.id)}/audio`;audio.style.width='100%';
      row.append(top,audio);list.append(row);
    }
  }
  const sel=$('clip-music-select');
  if(sel){
    sel.replaceChildren();
    if(!offloadedTracks.length){
      sel.append(el('option','','No offloaded music yet — click "+ Offload more music"'));
      $('clip-music-audio').hidden=true;
    }else{
      for(const t of offloadedTracks){
        const o=el('option','',`${t.title} (${Math.round(t.duration||0)}s)`);o.value=t.id;sel.append(o);
      }
      if(selectId&&offloadedTracks.some(t=>t.id===selectId))sel.value=selectId;
      syncClipMusicPreview();
    }
  }
}
function syncClipMusicPreview(){
  const id=$('clip-music-select').value;
  const found=offloadedTracks.find(t=>t.id===id);
  const player=$('clip-music-audio');
  if(found){player.src=`/api/music-library/${encodeURIComponent(id)}/audio`;player.hidden=false;}else{player.removeAttribute('src');player.hidden=true;}
}
async function uploadMusicFiles(fileList){
  const files=[...(fileList||[])];
  if(!files.length)return;
  $('music-library-error').textContent='';
  $('music-drop-label').textContent=`Uploading ${files.length} track${files.length===1?'':'s'}…`;
  try{
    const fd=new FormData();
    for(const f of files)fd.append('audio',f);
    const res=await api('/api/music-library',{method:'POST',body:fd});
    await loadOffloadedTracks(res.track?.id);
    toast(`Offloaded ${res.count||1} track${(res.count||1)===1?'':'s'} into Relay's music library!`);
  }catch(e){$('music-library-error').textContent=e.message;}finally{
    $('music-drop-label').textContent='Drop music files here or click to offload (multiple allowed)';
    $('music-library-files').value='';
  }
}
async function openMusicLibrary(){
  $('music-library-error').textContent='';
  $('music-library-dialog').showModal();
  try{await loadOffloadedTracks();}catch(e){$('music-library-error').textContent=e.message;}
}
async function openClipMusic(clip){
  clipMusicId=clip.id;
  const bgm=clip.background_music;
  const blocked=!!clip.music_blocked_reason;
  $('clip-music-name').textContent=(clip.metadata?.youtube_title||clip.filename)+(bgm?` · Active: ${bgm.title} (Clip ${bgm.clip_volume}% / Music ${bgm.music_volume}%)`:' · Original clip audio');
  $('clip-music-video').src=`/api/clips/${clip.id}/video?v=${encodeURIComponent(bgm?.applied_at||clip.created_at||Date.now())}`;
  $('cm-clip-vol').value=bgm?.clip_volume??100;
  $('cm-clip-vol-label').textContent=$('cm-clip-vol').value+'%';
  $('cm-bg-vol').value=bgm?.music_volume??20;
  $('cm-bg-vol-label').textContent=$('cm-bg-vol').value+'%';
  $('cm-offset').value=bgm?.music_offset??0;
  $('cm-duck').checked=bgm?bgm.duck_under_speech!==false:true;
  $('cm-remove-btn').hidden=!bgm;
  $('cm-apply-btn').disabled=blocked;
  $('clip-music-error').textContent=blocked?('Overruled by campaign rules: '+clip.music_blocked_reason+(bgm?' — click Remove music to comply.':'')):'';
  $('clip-music-dialog').showModal();
  try{await loadOffloadedTracks(bgm?.track_id);}catch(e){$('clip-music-error').textContent=e.message;}
}
$('open-music-library').addEventListener('click',openMusicLibrary);
$('clip-music-offload-btn').addEventListener('click',openMusicLibrary);
$('music-library-files').addEventListener('change',e=>uploadMusicFiles(e.target.files));
const mdz=$('music-dropzone');
mdz.addEventListener('dragover',e=>{e.preventDefault();mdz.classList.add('drag');});
mdz.addEventListener('dragleave',()=>mdz.classList.remove('drag'));
mdz.addEventListener('drop',e=>{e.preventDefault();mdz.classList.remove('drag');uploadMusicFiles(e.dataTransfer.files);});
$('clip-music-select').addEventListener('change',syncClipMusicPreview);
$('cm-clip-vol').addEventListener('input',()=>{$('cm-clip-vol-label').textContent=$('cm-clip-vol').value+'%';});
$('cm-bg-vol').addEventListener('input',()=>{$('cm-bg-vol-label').textContent=$('cm-bg-vol').value+'%';});
for(const btn of document.querySelectorAll('[data-cm-preset]')){
  btn.addEventListener('click',()=>{$('cm-bg-vol').value=btn.dataset.cmPreset;$('cm-bg-vol-label').textContent=btn.dataset.cmPreset+'%';});
}
$('cm-remove-btn').addEventListener('click',async()=>{
  if(!clipMusicId)return;
  $('cm-remove-btn').disabled=true;$('clip-music-error').textContent='';
  try{
    await post(`/api/clips/${clipMusicId}/music`,{remove:true});
    $('cm-remove-btn').hidden=true;
    $('clip-music-video').src=`/api/clips/${clipMusicId}/video?v=${Date.now()}`;
    $('clip-music-name').textContent='Original clip audio restored (no background music).';
    toast('Background music removed — original audio restored.');
    await load();
  }catch(e){$('clip-music-error').textContent=e.message;}finally{$('cm-remove-btn').disabled=false;}
});
$('clip-music-form').addEventListener('submit',async e=>{
  e.preventDefault();if(!clipMusicId)return;
  const trackId=$('clip-music-select').value;
  if(!offloadedTracks.some(t=>t.id===trackId)){$('clip-music-error').textContent='Offload at least one music file first using "+ Offload more music".';return;}
  const b=$('cm-apply-btn');b.disabled=true;$('clip-music-error').textContent='';
  try{
    const res=await post(`/api/clips/${clipMusicId}/music`,{
      track_id:trackId,
      clip_volume:Number($('cm-clip-vol').value),
      music_volume:Number($('cm-bg-vol').value),
      music_offset:Number($('cm-offset').value||0),
      duck_under_speech:$('cm-duck').checked,
    });
    const bgm=res.background_music;
    $('cm-remove-btn').hidden=false;
    $('clip-music-video').src=`/api/clips/${clipMusicId}/video?v=${encodeURIComponent(bgm?.applied_at||Date.now())}`;
    $('clip-music-name').textContent=`Applied: ${bgm.title} (Clip ${bgm.clip_volume}% / Music ${bgm.music_volume}%) — play preview above!`;
    toast(`Mixed "${bgm.title}" at ${bgm.music_volume}% music / ${bgm.clip_volume}% clip!`);
    await load();
  }catch(err){$('clip-music-error').textContent=err.message;}finally{b.disabled=false;}
});
$('clip-music-dialog').addEventListener('close',()=>{$('clip-music-audio').pause();$('clip-music-video').pause();});
$('music-library-dialog').addEventListener('close',()=>{for(const a of $('music-library-list').querySelectorAll('audio'))a.pause();});
async function openInbox(){try{const r=await post('/api/inbox/open');toast('Opened Inbox folder: '+r.path);}catch(e){toast(e.message);}}
$('open-inbox').addEventListener('click',openInbox);
$('settings-open-inbox').addEventListener('click',openInbox);
$('scan-inbox').addEventListener('click',async()=>{try{const r=await post('/api/inbox/scan');toast(r.imported?`Imported ${r.imported} video${r.imported===1?'':'s'} from Inbox.`:'No new MP4 files found in Inbox.');await load();loadStorage();}catch(e){toast(e.message);}});
for(const tab of document.querySelectorAll('.filter-tab')){
  tab.addEventListener('click',()=>{
    activeFilter=tab.dataset.filter;
    for(const t of document.querySelectorAll('.filter-tab'))t.classList.toggle('active',t===tab);
    render();
  });
}
$('library-search').addEventListener('input',e=>{searchQuery=e.target.value;render();});
load();
loadStorage();
// Local library refresh only. Remote status is an explicit read, never a new submission.
setInterval(()=>{if(!document.hidden && ![...document.querySelectorAll('dialog')].some(d=>d.open))load();},5000);
