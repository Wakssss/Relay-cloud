'use strict';
(()=>{
 const panel=el('section','studio-panel');panel.id='music-panel';panel.append(el('h2','','Song & beat timing'),el('p','hint','Upload a song for this source. Each new clip starts at your song offset. Zoom-ins and returns snap to detected beats; dialogue and captions keep their timing. Campaign rules take priority.'));
 const file=el('input');file.type='file';file.accept='.mp3,.wav,.m4a,.aac,.ogg,.flac';const label=el('label','','Song file (up to 100 MB / 10 minutes)');label.append(file);
 const offset=el('input');offset.type='number';offset.min=0;offset.step=.01;offset.value=0;const ol=el('label','','Start song at (seconds)');ol.append(offset);
 const gain=el('input');gain.type='number';gain.min=-36;gain.max=0;gain.step=1;gain.value=-18;const gl=el('label','','Song volume (dB; -18 is quiet, 0 is loudest)');gl.append(gain);
 const status=el('p','hint');status.setAttribute('role','status');const player=el('audio');player.controls=true;player.preload='none';
 const controls=el('div','card-actions');const upload=button('Upload & detect beats',async()=>{if(!file.files[0])return toast('Choose a song first.');const body=new FormData();body.append('music',file.files[0]);await act(()=>api(`/api/studio/${current().id}/music`,{method:'POST',body}));file.value='';});
 const save=button('Save song settings',()=>act(()=>post(`/api/studio/${current().id}/music`,{offset:Number(offset.value),gain_db:Number(gain.value)})));
 const detach=button('Remove song from future renders',()=>act(()=>post(`/api/studio/${current().id}/music`,{detach:true})));
 controls.append(upload,save,detach);panel.append(label,ol,gl,controls,status,player);document.getElementById('sound-effects-panel').after(panel);
 let signature='';async function act(fn){try{upload.disabled=save.disabled=detach.disabled=true;await fn();signature='';await load();}catch(e){toast(e.message);refresh();}}
 function refresh(){const s=current();if(!s)return;const m=s.music;const next=s.id+JSON.stringify(m);if(signature!==next){signature=next;offset.value=m?.offset||0;gain.value=m?.gain_db??-18;const url=m?`/api/studio/${s.id}/music/audio?v=${m.id}`:'';if(url)player.src=url;else player.removeAttribute('src');}
 upload.disabled=busy(s);save.disabled=detach.disabled=busy(s)||!m;offset.disabled=gain.disabled=busy(s)||!m;player.hidden=!m;
 status.textContent=s.state==='analysing_music'?'Detecting song beats on this PC…':m?`${m.filename} · ${m.beats.length} detected beats${m.bpm?' · estimated '+m.bpm+' BPM':''}. ${m.beats.length?'Review timing in the rendered export.':'No reliable beat grid: song can play, but zoom cuts will be skipped.'}`:'No song attached. Zoom cuts currently follow speech cues.';
 if(s.music_policy?.allowed===false)status.textContent+=' Song will be skipped: '+s.music_policy.reason;
 }
 player.addEventListener('play',()=>{if(player.currentTime<Number(offset.value))player.currentTime=Number(offset.value);});
 window.relayMusic={refresh,reset:()=>{signature='';player.pause();refresh();}};
})();
