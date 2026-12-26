"""Local campaign draft generation; only owner acceptance imports a library draft."""
from datetime import datetime,timezone
import hashlib,json,shutil,threading,uuid
from flask import request,jsonify
from studio_campaign import campaign_plan,check_campaign
from caption_styles import ALL_STYLES,reserve_caption_style
from zoom_cuts import zoom_policy,plan_zoom_cuts
from render_enhancements import settings


def install(app,store,data,ctx):
    get,save,lock=ctx['get'],ctx['save'],ctx['lock']
    controls={}
    now=lambda:datetime.now(timezone.utc).isoformat()

    def record_decision(source,entry,feedback):
        moment=next((m for m in source['moments'] if m['id']==entry['moment']['id']),None)
        if moment is None:
            moment=dict(entry['moment']);source['moments'].append(moment)
        moment['feedback']=feedback
        job=source.get('automatic_job',{})
        entries=[e for e in source['exports'] if e.get('automatic_job_id')==job.get('id') and e['state']=='ready']
        pending=sum(e.get('automatic_decision')=='pending' for e in entries)
        if entries and job.get('state') not in ('running',):
            job.update(state='review' if pending else 'complete',phase=f'{pending} draft(s) awaiting a decision' if pending else 'All generated drafts reviewed')

    @app.post('/api/studio/<id>/automatic')
    def start(id):
        body=request.get_json(silent=True) or {}
        count=body.get('count',5)
        if type(count) is not int or not (1<=count<=5):raise ValueError('Choose between 1 and 5 clips per Automatic batch.')
        style=body.get('caption_style','cycle')
        if style!='cycle' and style not in ALL_STYLES:raise ValueError('Choose a valid caption style.')
        variant=body.get('variant','fit')
        if variant not in ('crop','fit'):raise ValueError('Choose crop or full frame.')
        with lock:
            source=get(id);ctx['require_idle'](source)
            if not source.get('campaign'):raise ValueError('Attach a campaign first.')
            plan=campaign_plan(app.config['CAMPAIGNS'],source['campaign']['id'])
            if not plan.get('rules_complete'):raise ValueError('Save the complete campaign rules before Automatic generation.')
            if not source.get('info'):raise ValueError('Inspect the source first.')
            if not source.get('cues') and not source['info'].get('audio'):raise ValueError('This source has no audio to transcribe. Import a transcript first.')
            if shutil.disk_usage(data).free<250*1024**2:raise ValueError('Free at least 250 MB before Automatic generation.')
            if plan['layout']=='fit':variant='fit'
            source['campaign']=plan
            job={'id':uuid.uuid4().hex,'state':'running','phase':'Queued','started_at':now(),'count':count,'completed':0,'variant':variant,'caption_style':style}
            source.setdefault('automatic_history',[]).extend([source['automatic_job']] if source.get('automatic_job') else [])
            source.update(automatic_job=job,state='automatic',error='');save(source)
            event=threading.Event();controls[id]=event
        def work():
            ctx['render_context'].cancel=event
            try:
                def check():ctx['check_cancelled']()
                def phase(text):
                    with lock:
                        latest=get(id);latest['automatic_job']['phase']=text;save(latest)
                check();source=get(id)
                if not source.get('cues'):
                    from transcript_quality import build_whisper_prompt
                    folder=ctx['root']/id/('transcript-'+uuid.uuid4().hex)
                    prompt_hint=build_whisper_prompt(filename=source.get('source_title') or source.get('filename',''),campaign=plan)
                    used_groq=False
                    vault_obj=app.config.get('VAULT')
                    if vault_obj is not None:
                        try:
                            from groq_ai import transcribe_via_groq
                            phase('Transcribing via Groq Whisper Turbo')
                            used_groq=transcribe_via_groq(vault_obj,source['video'],folder,prompt_hint=prompt_hint)
                        except Exception:
                            used_groq=False
                    if not used_groq:
                        phase('Transcribing locally')
                        from local_transcription import transcription_command
                        cmd=transcription_command(source['video'],folder,data_dir=data,voyager_path=shutil.which('voyager'),prompt_hint=prompt_hint)
                        if not cmd:raise ValueError('Transcription is unavailable. Save a Groq API key in AI Settings or import an SRT.')
                        ctx['run'](cmd,timeout=1800)
                    raw_tr=json.loads((folder/'transcript.json').read_text(encoding='utf-8-sig'))
                    cues=ctx['normalized_cues'](raw_tr,source['info']['duration'],keep_word_times=True)
                    if not cues:raise ValueError('No usable speech transcript was produced. Import a corrected transcript.')
                    origin_lbl='Groq Whisper Turbo (Automatic)' if used_groq else f"Local Automatic transcription ({raw_tr.get('model') or 'distil-large-v3'})"
                    with lock:
                        source=get(id);source.update(cues=cues,transcript_count=len(cues),transcript_origin=origin_lbl);save(source)
                phase('Analysing audio energy & selecting moments');check();source=get(id)
                energy=source.get('audio_energy')
                if not energy and source.get('info',{}).get('audio'):
                    from audio_energy import analyze_audio_energy
                    energy=analyze_audio_energy(source['video'])
                    if energy:
                        with lock:
                            latest=get(id);latest['audio_energy']=energy;save(latest)
                excluded=[m for m in source.get('moments',[]) if m.get('feedback') in ('keep','reject')]+source.get('removed_rejected_moments',[])
                excluded += [e['moment'] for e in source.get('exports',[]) if e.get('automatic') and e.get('state') not in ('error','cancelled','interrupted')]
                moments=ctx['suggest'](source['cues'],source['info']['duration'],plan,'campaign',excluded=excluded,source_context=source.get('filename',''),audio_energy=energy)[:count]
                if not moments:raise ValueError('No new suitable campaign moments found. Review the transcript or choose another source; existing decisions are preserved.')
                for n,moment in enumerate(moments,1):
                    check()
                    current_plan=campaign_plan(app.config['CAMPAIGNS'],plan['id'])
                    if current_plan['rules_hash']!=plan['rules_hash']:raise ValueError('Campaign rules changed. Start a new Automatic batch with the updated brief.')
                    captions=plan['captions']!='off'
                    check_campaign(plan,moment,captions,variant)
                    policy=zoom_policy(source)
                    chosen_style=(reserve_caption_style(store) if style=='cycle' else style) if captions else 'standard'
                    moment.update(caption_style=chosen_style,render_variant=variant,finishing=settings({},plan),sfx=[],zoom_cuts=ctx['plan_zooms'](source['cues'],moment,plan) if policy['default_on'] and variant=='crop' else [],zoom_note=policy['reason'])
                    entry={'id':uuid.uuid4().hex,'state':'rendering','moment':moment,'captions':captions,'campaign':plan,'variants':[variant],'automatic':True,'automatic_job_id':job['id'],'automatic_decision':'pending','warnings':[],
                           'editorial_review':{'kind':'pending_owner_review'},'engagement_features':ctx['features'](moment,source['cues']),'engagement_feature_kind':'transcript'}
                    with lock:
                        latest=get(id);latest['moments'].append(moment);latest['exports'].append(entry);latest['automatic_job']['phase']=f'Rendering draft {n} of {len(moments)}';save(latest)
                    warnings=ctx['render_pair'](source,moment,ctx['root']/id/entry['id'],captions)
                    with lock:
                        latest=get(id);saved=next(e for e in latest['exports'] if e['id']==entry['id']);saved.update(state='ready',warnings=warnings+['Automatic draft: watch the full clip before Accept. Transcript signals cannot certify humour, action, audio quality or spoilers.']);latest['automatic_job']['completed']+=1;save(latest)
                with lock:
                    latest=get(id);latest.update(state='ready',error='');latest['automatic_job'].update(state='review',phase=('Waiting for Accept or Decline' if len(moments)==count else f'Only {len(moments)} of {count} qualifying new moments found; review available drafts or use more footage'),finished_at=now());save(latest)
            except Exception as exc:
                cancelled=event.is_set()
                with lock:
                    latest=get(id);message='Automatic generation cancelled; completed drafts are preserved.' if cancelled else str(exc)[:1000]
                    latest.update(state='ready' if cancelled else 'error',error='' if cancelled else message)
                    latest['automatic_job'].update(state='cancelled' if cancelled else 'error',phase=message,finished_at=now())
                    for entry in latest.get('exports',[]):
                        if entry.get('automatic_job_id')==job['id'] and entry['state']=='rendering':entry.update(state='cancelled' if cancelled else 'error',error=message)
                    save(latest)
            finally:
                ctx['render_context'].cancel=None
                with lock:controls.pop(id,None)
        ctx['executor'].submit(work)
        return jsonify(ok=True,job=job),202

    @app.post('/api/studio/<id>/automatic/cancel')
    def cancel(id):
        with lock:
            event=controls.get(id)
            if not event:return jsonify(ok=True)
            event.set();source=get(id);source['automatic_job']['phase']='Cancelling; waiting for local task to stop';save(source)
        return jsonify(ok=True)

    @app.post('/api/studio/<id>/exports/<export_id>/decision')
    def decide(id,export_id):
        body=request.get_json(silent=True) or {};decision=body.get('decision')
        if decision not in ('accept','decline'):raise ValueError('Choose Accept or Decline.')
        with lock:
            source=get(id);ctx['require_idle'](source)
            entry=next((e for e in source['exports'] if e['id']==export_id and e.get('automatic')),None)
            if not entry or entry['state']!='ready':raise ValueError('Wait for this automatic draft to finish.')
            prior=entry.get('automatic_decision','pending')
            if prior=='accepted':
                if decision=='accept':return jsonify(ok=True,id=entry['library_receipts'][0]['clip_id'])
                raise ValueError('Already accepted into the library. The library copy is preserved.')
            if prior=='declined':
                if decision=='decline':return jsonify(ok=True)
                raise ValueError('This draft was declined. Start another batch or select a moment manually.')
            if decision=='decline':
                entry.update(automatic_decision='declined',decided_at=now())
                record_decision(source,entry,'reject');save(source)
                return jsonify(ok=True)
            if body.get('reviewed') is not True:raise ValueError('Watch the full clip and review the campaign rules before Accept.')
            plan=campaign_plan(app.config['CAMPAIGNS'],entry['campaign']['id'])
            if plan['rules_hash']!=entry['campaign']['rules_hash']:raise ValueError('Rules changed since generation. Generate a new draft under the current brief.')
            variant=entry['variants'][0];check_campaign(plan,entry['moment'],entry['captions'],variant)
            provenance={'source_id':id,'moment_id':entry['moment']['id'],'export_id':export_id,'variant':variant,'campaign':plan,'automatic':True,'features':entry.get('engagement_features')}
            # Recover an import whose final receipt write was interrupted; never duplicate it.
            existing=next((c for c in store.clips() if all((c.get('studio_provenance') or {}).get(k)==v for k,v in {'source_id':id,'export_id':export_id,'variant':variant}.items())),None)
            platforms = body['platforms'] if isinstance(body.get('platforms'), list) else store.settings().get('platforms', [])
            clip_id=existing['id'] if existing else ctx['import_export'](ctx['root']/id/export_id/(variant+'.mp4'),entry['moment']['hook'],source['filename'],platforms,provenance)
            entry.update(automatic_decision='accepted',decided_at=now(),review_archived_at=now(),sent_clip_id=clip_id,editorial_review={'kind':'owner_review','confirmed_at':now()},library_receipts=[{'clip_id':clip_id,'variant':variant,'added_at':now()}])
            record_decision(source,entry,'keep');save(source)
        return jsonify(ok=True,id=clip_id)
