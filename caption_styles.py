"""Caption appearance presets and honest word-reveal timing."""
import re

DYNAMIC_STYLES=('clean_reveal','highlight_reveal','bold_pop','mint_focus','comic_punch')
ALL_STYLES=('standard','cinema',*DYNAMIC_STYLES)
STYLE_CYCLE=('highlight_reveal','bold_pop','mint_focus','comic_punch','clean_reveal','cinema','standard')


def reserve_caption_style(store):
    """Shared persistent sequence for manual and Automatic exports, including restarts."""
    with store.connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS caption_style_cycle (id INTEGER PRIMARY KEY, next_index INTEGER NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT next_index FROM caption_style_cycle WHERE id=1').fetchone()
        index=row['next_index'] if row else 0
        db.execute('INSERT OR REPLACE INTO caption_style_cycle VALUES (1,?)',((index+1)%len(STYLE_CYCLE),))
    return STYLE_CYCLE[index%len(STYLE_CYCLE)]


def preset_appearance(style,text,width=1080,height=1920):
    """Return drawtext settings in output pixels, within a conservative safe width."""
    presets={
        'bold_pop':(64,'white',5,3,.67,None,False),
        'mint_focus':(52,'white',3,2,.68,'0x83FFBF',False),
        'comic_punch':(64,'0xFFE066',5,4,.62,None,False),
        'cinema':(44,'white',1,2,.78,None,True),
    }
    if style not in presets:return None
    size,color,border,shadow,y,active,box=presets[style]
    scale=width/1080
    longest=max((len(line) for line in text.splitlines()),default=1)
    size=min(size,900/max(1,longest)/.68)*scale
    appearance=(f'fontsize={size}:fontcolor={color}:borderw={border*scale}:bordercolor=black@0.95:'
                f'shadowcolor=black@0.65:shadowx={shadow*scale}:shadowy={shadow*scale}:'
                f'box={int(box)}:boxcolor=black@0.55:boxborderw={16*scale}:'
                f'x=(w-text_w)/2:y={height*y}-(text_h/2)')
    return {'size':size,'filter':appearance,'active_color':active,'y':f'{height*y}-(text_h/2)'}


def reveal_cues(cues,start,end):
    words=[]
    for cue in cues:
        if cue['end']<=start or cue['start']>=end:continue
        for segment in cue.get('words') or [cue]:
            tokens=segment['text'].split()
            for i,text in enumerate(tokens):
                a=segment['start']+(segment['end']-segment['start'])*i/len(tokens)
                b=segment['start']+(segment['end']-segment['start'])*(i+1)/len(tokens)
                if b<=start or a>=end:continue
                # Avoid displaying an entire partially clipped phrase at the cut.
                words.append({'start':max(0,a-start),'end':min(end,b)-start,'text':text.upper(),
                    'estimated':not cue.get('words') or len(tokens)>1})
    words.sort(key=lambda w:w['start']);phrases=[];phrase=[]
    for word in words:
        if phrase and (len(phrase)>=3 or len(' '.join(w['text'] for w in phrase)+' '+word['text'])>18 or word['start']-phrase[-1]['end']>.45):
            phrases.append(phrase);phrase=[]
        phrase.append(word)
        if re.search(r'[.!?]["\u201d\u2019]*$',word['text']):phrases.append(phrase);phrase=[]
    if phrase:phrases.append(phrase)
    events=[]
    for k,phrase in enumerate(phrases):
        next_phrase=phrases[k+1][0]['start'] if k+1<len(phrases) else end-start
        for i,word in enumerate(phrase):
            finish=phrase[i+1]['start'] if i+1<len(phrase) else min(next_phrase,word['end']+.25,end-start)
            if finish>word['start']:
                events.append({'start':word['start'],'end':finish,'text':' '.join(w['text'] for w in phrase[:i+1]),'active_text':word['text'],
                    'prefix':' '.join(w['text'] for w in phrase[:i])+(' ' if i else ''),'estimated':any(w['estimated'] for w in phrase)})
    return events
