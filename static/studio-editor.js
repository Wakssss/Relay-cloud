'use strict';
// CutVelo's own editing workspace. No SquidSwift code or assets are embedded.
(()=>{
  const dialog=document.getElementById('moment-dialog'),form=document.getElementById('moment-form'),player=document.getElementById('source-player');
  const make=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;};
  const action=(text,fn)=>{const b=make('button','secondary',text);b.type='button';b.onclick=fn;return b;};
  dialog.classList.add('relay-edit-dialog');
  const header=form.querySelector('.dialog-head');header.querySelector('h2').textContent='CutVelo Editor';
  const body=make('div','edit-workspace'),bin=make('aside','edit-bin'),center=make('section','edit-center'),inspector=make('aside','edit-inspector');
  bin.append(make('span','eyebrow','MEDIA & MOMENTS'),make('p','hint','Select a suggested cut to preview it. Save your current edit before switching.'));
  const mediaName=make('strong'),momentList=make('div');bin.append(mediaName,momentList);
  const stage=make('div','edit-stage'),screen=make('div','edit-screen'),caption=make('div','edit-caption');stage.append(screen);screen.append(caption);
  const toolbar=make('div','edit-toolbar'),time=make('span','edit-time'),mode=make('select');mode.setAttribute('aria-label','Preview framing');mode.add(new Option('Vertical crop','crop'));mode.add(new Option('Full frame','fit'));
  let cutEnd=null;
  toolbar.append(action('Play / pause',()=>{cutEnd=null;if(player.paused)player.play().catch(e=>toast(e.message));else player.pause();}),action('Play selected cut',()=>{player.currentTime=Number(form.elements.start.value);cutEnd=Number(form.elements.end.value);player.play().catch(e=>toast(e.message));}),mode,time);
  center.append(stage,toolbar,make('p','hint','Framing and caption preview. Full-frame blur and final caption sizing are applied during rendering.'));
  // Keep existing form fields and their save/review behavior.
  for(const node of [...form.children])if(node!==header)inspector.append(node);
  const styles=make('fieldset');styles.append(make('legend','','Live caption preview'));
  const presetLabel=make('label','','Caption style preset'),preset=make('select');
  for(const [val,txt] of [
    ['standard','Standard · custom size & position'],
    ['clean_reveal','Clean word-reveal · uppercase centred'],
    ['highlight_reveal','Active-word highlight · yellow emphasis'],
    ['doom_editorial','Doom Editorial · Cinzel serif + emerald highlight'],
    ['cinema_serif','Cinema Serif · tracked metallic Cinzel'],
    ['editorial_italic','Editorial Italic · cinema dialogue serif'],
    ['gothic_aura','Gothic Aura · blackletter + crimson highlight'],
    ['bold_pop','Bold Pop · large outline'],
    ['mint_focus','Mint Focus · mint active words'],
    ['cinema','Cinema · lower dark panel'],
    ['comic_punch','Comic Punch · warm yellow bold'],
  ])preset.add(new Option(txt,val));
  presetLabel.append(preset);styles.append(presetLabel);
  for(const [name,title,min,max,value] of [['caption_size','Text size',24,80,48],['caption_y','Vertical position (%)',15,85,58.33]]){const label=make('label','',title),input=make('input');input.type='number';input.min=min;input.max=max;input.step=1;input.name=name;input.value=value;label.append(input);styles.append(label);}
  const colorLabel=make('label','','Text colour'),color=make('select');color.name='caption_color';color.add(new Option('White','white'));color.add(new Option('Yellow','yellow'));colorLabel.append(color);styles.append(colorLabel);
  const sampleLabel=make('label','','Fallback sample text (when no transcript)'),sample=make('input');sample.value='Your captions appear here';sample.maxLength=100;sampleLabel.append(sample);styles.append(sampleLabel,make('p','hint','Plays real transcript captions live when available, or sample text otherwise.'));
  inspector.insertBefore(styles,inspector.querySelector('.card-actions'));
  const autoCropBtn=action('Auto-center subject',async()=>{
    const source=current();if(!source)return;
    autoCropBtn.disabled=true;const prev=autoCropBtn.textContent;autoCropBtn.textContent='Analysing…';
    try{
      const r=await post(`/api/studio/${source.id}/auto-reframe`,{start:value('start'),end:value('end')});
      form.elements.crop_x.value=Math.round(r.crop_x);
      paint();
      toast(`Subject centred at ${Math.round(r.crop_x)}% (${(r.keyframes||[]).length} tracked points).`);
    }catch(e){toast(e.message);}finally{autoCropBtn.disabled=false;autoCropBtn.textContent=prev;}
  });
  form.elements.crop_x.closest('label')?.after(autoCropBtn);
  let liveCues=[],cuesSourceId=null;
  function parseSrtCues(srt){
    const out=[];const blocks=String(srt||'').replace(/\r/g,'').trim().split(/\n\s*\n/);
    const sec=s=>{const [h,m,rest]=s.replace(',','.').split(':');return Number(h)*3600+Number(m)*60+Number(rest);};
    for(const b of blocks){
      const m=b.match(/(\d{2,}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2,}:\d{2}:\d{2}[,.]\d{3})[^\n]*\n([\s\S]+)/);
      if(m)out.push({start:sec(m[1]),end:sec(m[2]),text:m[3].replace(/<[^>]+>/g,'').replace(/\s+/g,' ').trim()});
    }
    return out;
  }
  async function loadLiveCues(sourceId){
    if(!sourceId||cuesSourceId===sourceId)return;
    cuesSourceId=sourceId;liveCues=[];
    try{const r=await api(`/api/studio/${sourceId}/transcript`);liveCues=parseSrtCues(r.srt);paint();}catch{}
  }
  function renderCaptionOverlay(now){
    const cue=liveCues.find(c=>now>=c.start&&now<=c.end);
    const raw=cue?cue.text:sample.value;
    caption.hidden=!raw;
    if(!raw)return;
    const style=preset.value,scale=screen.clientWidth/1080;
    caption.style.background='';caption.style.padding='';caption.style.webkitTextStroke='';caption.style.textShadow='';caption.style.transform='';caption.style.fontFamily='';caption.style.fontStyle='';caption.style.letterSpacing='';
    const text=(style==='cinema'||style==='standard'||style==='editorial_italic')?raw:raw.toUpperCase();
    if(style==='standard'){
      caption.textContent=text;caption.style.top=value('caption_y')+'%';caption.style.fontSize=(value('caption_size')*scale)+'px';caption.style.color=color.value;caption.style.background='#00000073';caption.style.padding='4px 8px';
      return;
    }
    caption.style.top=(style==='cinema'||style==='doom_editorial'||style==='cinema_serif'||style==='editorial_italic'||style==='gothic_aura')?'72%':'50%';caption.style.transform='translateY(-50%)';
    caption.style.fontSize=Math.max(11,(style==='bold_pop'||style==='comic_punch'||style==='gothic_aura'?54:style==='cinema'?36:46)*scale)+'px';
    caption.style.color=style==='comic_punch'?'#ffe066':'white';
    if(style==='doom_editorial'||style==='cinema_serif'){caption.style.fontFamily='Georgia,serif';caption.style.letterSpacing='0.12em';}
    if(style==='editorial_italic'){caption.style.fontFamily='Georgia,serif';caption.style.fontStyle='italic';}
    if(style==='gothic_aura'){caption.style.fontFamily='Georgia,serif';caption.style.letterSpacing='0.06em';}
    caption.style.background=(style==='cinema'||style==='doom_editorial'||style==='editorial_italic')?'#00000066':'transparent';
    caption.style.padding=(style==='cinema'||style==='doom_editorial'||style==='editorial_italic')?'6px 12px':'0';
    if(style==='bold_pop'||style==='comic_punch'){caption.style.webkitTextStroke='1px black';caption.style.textShadow='2px 2px 0 black';}
    else caption.style.textShadow='1px 2px 5px #000d';
    if(style==='highlight_reveal'||style==='mint_focus'||style==='doom_editorial'||style==='gothic_aura'){
      const words=text.split(' ');const activeIdx=cue?Math.min(words.length-1,Math.floor(((now-cue.start)/Math.max(.1,cue.end-cue.start))*words.length)):words.length-1;
      caption.replaceChildren();
      const hiCol=style==='mint_focus'?'#83ffbf':style==='doom_editorial'?'#50f0a4':style==='gothic_aura'?'#f24c30':'yellow';
      words.forEach((w,idx)=>{const sp=make('span','',w+(idx<words.length-1?' ':''));if(idx===activeIdx)sp.style.color=hiCol;caption.append(sp);});
    }else caption.textContent=text;
  }
  const timeline=make('section','edit-timeline'),ruler=make('div','edit-ruler'),track=make('div','edit-track'),selection=make('div','edit-selection'),head=make('div','edit-head'),left=make('button','edit-handle','IN'),right=make('button','edit-handle','OUT');
  for(const [handle,label] of [[left,'Cut start'],[right,'Cut end']]){handle.type='button';handle.setAttribute('aria-label',label+' trim handle');}
  selection.append(left,make('span','','Selected video'),right);track.append(selection,head);
  const trackTitle=make('div','edit-toolbar'),bounds=make('span');trackTitle.append(make('strong','','VIDEO TRACK'),action('Fit cut',()=>{zoom=true;paint();}),action('Full footage',()=>{zoom=false;paint();}),action('Set IN here',()=>setBoundary('start',player.currentTime)),action('Set OUT here',()=>setBoundary('end',player.currentTime)),bounds);
  timeline.append(trackTitle,ruler,track,make('p','hint','Drag IN / OUT to trim. Click the track to seek. Arrow keys on a handle move it by 0.1 seconds; Shift moves by 1 second. Times refer to the original footage.'));
  body.append(bin,center,inspector);form.append(body,timeline);
  const placeholder=document.createComment('source-player position');let zoom=true,viewStart=0,viewEnd=1,duration=1,drag=null;
  const value=name=>Number(form.elements[name].value);
  const stamp=n=>{const m=Math.floor(n/60);return m+':'+(n%60).toFixed(1).padStart(4,'0');};
  function setBoundary(name,n){
    const other=name==='start'?value('end'):value('start');
    const low=name==='start'?Math.max(0,other-180):other+3,high=name==='start'?other-3:Math.min(duration,other+180);
    form.elements[name].value=Math.max(low,Math.min(high,n)).toFixed(2);paint();
  }
  function paint(){
    const a=value('start'),b=value('end');if(!Number.isFinite(a)||!Number.isFinite(b))return;
    if(!drag){const pad=Math.max(5,(b-a)*.3);viewStart=zoom?Math.max(0,a-pad):0;viewEnd=zoom?Math.min(duration,b+pad):duration;}
    const span=Math.max(.01,viewEnd-viewStart),pct=n=>100*(n-viewStart)/span;
    selection.style.left=pct(a)+'%';selection.style.width=Math.max(0,pct(b)-pct(a))+'%';head.style.left=Math.max(0,Math.min(100,pct(player.currentTime)))+'%';
    bounds.textContent=`IN ${stamp(a)}   OUT ${stamp(b)}   ${(b-a).toFixed(1)}s`;
    time.textContent=stamp(player.currentTime)+' / '+stamp(duration);
    ruler.replaceChildren(...Array.from({length:7},(_,i)=>make('span','',stamp(viewStart+span*i/6))));
    for(const [handle,n] of [[left,a],[right,b]])handle.title=stamp(n);
    screen.classList.toggle('fit',mode.value==='fit');player.style.objectPosition=value('crop_x')+'% center';
    renderCaptionOverlay(player.currentTime);
  }
  function seek(e){const rect=track.getBoundingClientRect();return viewStart+Math.max(0,Math.min(1,(e.clientX-rect.left)/rect.width))*(viewEnd-viewStart);}
  for(const [handle,name] of [[left,'start'],[right,'end']]){
    handle.addEventListener('pointerdown',e=>{e.preventDefault();drag=name;handle.setPointerCapture(e.pointerId);player.pause();});
    handle.addEventListener('pointermove',e=>{if(drag===name)setBoundary(name,seek(e));});
    handle.addEventListener('pointerup',()=>{drag=null;paint();});handle.addEventListener('pointercancel',()=>{drag=null;paint();});
    handle.addEventListener('keydown',e=>{if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();setBoundary(name,value(name)+(e.key==='ArrowLeft'?-1:1)*(e.shiftKey?1:.1));}});
  }
  track.addEventListener('pointerdown',e=>{if(e.target.closest('button'))return;player.currentTime=seek(e);paint();});
  form.addEventListener('input',paint);preset.addEventListener('change',paint);mode.addEventListener('change',paint);player.addEventListener('timeupdate',()=>{if(dialog.open){if(cutEnd!==null&&player.currentTime>=cutEnd){player.pause();player.currentTime=cutEnd;cutEnd=null;}paint();}});
  const resize=new ResizeObserver(()=>{if(dialog.open)paint();});resize.observe(screen);
  window.relayEditor={open(moment){
    duration=current()?.info?.duration||player.duration||1;zoom=true;cutEnd=null;
    for(const [key,fallback] of [['caption_size',48],['caption_y',58.33],['caption_color','white']])form.elements[key].value=moment?.[key]??fallback;
    mode.value=current()?.campaign?.layout==='fit'?'fit':'crop';mode.disabled=current()?.campaign?.layout==='fit';
    mediaName.textContent=current()?.filename||'';
    momentList.replaceChildren(...(current()?.moments||[]).map(m=>{const b=action(stamp(m.start)+' · '+m.hook,()=>{if(confirm('Switch cuts? Unsaved changes in this editor will be discarded.'))openMoment(m);});return b;}));
    if(!placeholder.parentNode){player.before(placeholder);screen.prepend(player);}
    loadLiveCues(current()?.id);
    previewTimes.hidden=true;previewEnd=null;player.pause();player.currentTime=value('start');requestAnimationFrame(paint);
  }};
  dialog.addEventListener('close',()=>{player.pause();player.style.objectPosition='';if(placeholder.parentNode)placeholder.replaceWith(player);});
})();
