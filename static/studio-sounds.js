'use strict';
(()=>{
 const create=(tag,text)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;return e;};
 const panel=create('section');panel.className='studio-panel';panel.id='sound-effects-panel';
 panel.append(create('h2','Sound effects · after transcription'),create('p','Enhance the reaction, leave the words clear. Suggestions are draft cues based on transcript wording; preview their context before rendering. Effects are quiet by default and duck under speech.'));
 const select=create('select');select.setAttribute('aria-label','Moment for sound effects');
 const controls=create('div');controls.className='card-actions';
 const draft=button('Suggest placements',()=>save(true)),add=button('Add an effect',()=>{if(!library.length||!moment())return;events.push({sound_id:library.find(x=>x.id==='bruh-sound-effect-26614')?.id||library[0].id,at:Math.min(2,Math.max(0,length()-1)),length:.5,gain_db:-12,reason:'Owner placement'});paint();}),saveButton=button('Save sound effects',()=>save(false));
 controls.append(draft,add,saveButton);const list=create('div'),status=create('p');status.className='hint';status.setAttribute('aria-live','polite');
 panel.append(select,controls,status,list);document.getElementById('transcript-status').closest('section').after(panel);
 let library=[],events=[],signature='',activeSource='',activeMoment='';
 const moment=()=>current()?.moments.find(m=>m.id===select.value),length=()=>{const m=moment();return m?m.end-m.start:0;};
 function refresh(){
  const source=current();if(!source)return;const old=select.value;const next=source.id+JSON.stringify(source.moments.map(m=>[m.id,m.sfx]));
  if(next===signature)return;signature=next;
  select.replaceChildren(...source.moments.map(m=>new Option(m.hook,m.id)));
  if(source.moments.some(m=>m.id===old))select.value=old;
  loadMoment();
 }
 function loadMoment(){activeSource=current()?.id;activeMoment=select.value;events=structuredClone(moment()?.sfx||[]);paint();}
 function paint(){
  list.replaceChildren();const available=!!moment()&&!busy(current());for(const b of [draft,add,saveButton])b.disabled=!available;
  status.textContent=!moment()?'Find moments after transcription to place effects.':events.length+' draft effect(s). Times are seconds from the start of this cut. Save changes, then enable effects in the Render dialog.';
  for(const [i,event] of events.entries()){
   const row=create('article');row.className='moment-row';const sound=create('select');sound.setAttribute('aria-label','Sound for cue '+(i+1));for(const item of library)sound.add(new Option(item.title,item.id));sound.value=event.sound_id;
   const audio=create('audio');audio.controls=true;audio.preload='none';audio.src='/api/studio/sounds/'+encodeURIComponent(event.sound_id)+'/audio';audio.style.width='100%';
   sound.onchange=()=>{event.sound_id=sound.value;event.length=Math.min(event.length,library.find(x=>x.id===sound.value).duration);paint();};row.append(sound);
   const fields=create('div');fields.className='two-col';
   for(const [key,label,min,max] of [['at','Start within cut (seconds)',0,length()],['length','Effect length (seconds)',.1,8],['gain_db','Effect volume (dB)',-36,0]]){const box=create('label',label),input=create('input');input.type='number';input.step=key==='gain_db'?1:.01;input.min=min;input.max=max;input.value=event[key];input.oninput=()=>event[key]=Number(input.value);box.append(input);fields.append(box);}
   row.append(fields,audio,create('p',event.reason||'Owner placement'),button('Remove',()=>{events.splice(i,1);paint();}),button('Preview cue in footage',()=>{const m=moment();if(!m)return;const player=document.getElementById('source-player');player.currentTime=m.start+event.at;player.play().catch(e=>toast(e.message));audio.currentTime=0;audio.volume=Math.pow(10,event.gain_db/20);audio.play().catch(e=>toast(e.message));audio.ontimeupdate=()=>{if(audio.currentTime>=event.length){audio.pause();audio.ontimeupdate=null;}};}));
   list.append(row);
  }
 }
 async function save(suggest){if(!moment())return;try{await post(`/api/studio/${activeSource}/moments/${activeMoment}/sounds`,suggest?{suggest:true}:{events});signature='';await load();toast('Sound cues saved. Preview them before rendering.');}catch(e){toast(e.message);}}
 select.onchange=loadMoment;window.relaySounds={refresh};
 (async()=>{try{library=(await api('/api/studio/sounds')).sounds;signature='';refresh();}catch(e){status.textContent=e.message;}})();
})();
