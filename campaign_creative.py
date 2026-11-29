"""Explainable transcript signals for creative formats actually requested in a brief."""
import re


def priorities(plan):
    text='\n'.join([(plan or {}).get('description',''),*(plan or {}).get('rules',[])]).lower()
    groups=[]
    if re.search(r'character moments|meet the characters|funny|comedy|one-liners',text):groups.append('Character / comedy moment')
    if re.search(r'music moments|musical|songs|earworms',text):groups.append('Original musical moment')
    if re.search(r'teasers|cliffhangers|unexpected|surprising',text):groups.append('Teaser / surprising setup')
    return groups


def score(cues,opening,plan):
    requested=priorities(plan)
    text=' '.join(c['text'] for c in cues).lower()
    scores={name:0 for name in requested}
    for name in requested:
        if name=='Character / comedy moment':
            scores[name]=2*len(re.findall(r'\b(?:laugh\w*|funny|jok\w*|ridiculous|seriously|kidding|what the|oh my|no way)\b',text))+int('?' in text)+int('!' in text)
        elif name=='Original musical moment':
            scores[name]=4*len(re.findall(r'\b(?:music|sing\w*|song|chorus|lyrics)\b|[♪♫]',text))
            lines=[re.sub(r'\W+',' ',c['text'].lower()).strip() for c in cues]
            if any(len(line.split())>=3 and lines.count(line)>1 for line in lines):scores[name]+=3
        else:
            scores[name]=2*len(re.findall(r'\b(?:wait|why|what|suddenly|secret|actually|never|unexpected|surprise)\b',text))
    category=max(scores,key=scores.get) if scores and max(scores.values())>0 else 'Campaign context / review required'
    points=min(12,scores.get(category,0)*2)
    return points,category
