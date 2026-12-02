"""Word timing helpers shared by free neural speech workers and captions."""
import re


def group_words(words):
    cues=[];group=[]
    for word in words:
        if group and (len(group)>=5 or len(' '.join(w['text'] for w in group+[word]))>34):
            cues.append({'start':group[0]['start'],'end':group[-1]['end'],'text':' '.join(w['text'] for w in group)})
            group=[]
        group.append(word)
        if re.search(r'[.!?。！？]["”’\']?$',word['text']):
            cues.append({'start':group[0]['start'],'end':group[-1]['end'],'text':' '.join(w['text'] for w in group)})
            group=[]
    if group:cues.append({'start':group[0]['start'],'end':group[-1]['end'],'text':' '.join(w['text'] for w in group)})
    return cues


def restore_punctuation(text,words):
    cursor=0;spans=[]
    for word in words:
        match=re.search(re.escape(word['text']),text[cursor:],re.I)
        if match:
            start,end=cursor+match.start(),cursor+match.end()
            spans.append((start,end));cursor=end
        else:spans.append((cursor,cursor))
    result=[]
    for i,word in enumerate(words):
        start,end=spans[i]
        limit=spans[i+1][0] if i+1<len(spans) else len(text)
        suffix=text[end:limit].strip()
        suffix=''.join(c for c in suffix if c in ',.!?;:，。！？；：') if not any(c.isalnum() for c in suffix) else ''
        result.append({**word,'text':(text[start:end] or word['text'])+suffix})
    return result


def estimated_words(text,start,end):
    tokens=re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*[^\w\s]*|[\u3400-\u9fff][，。！？；：]?",text)
    if not tokens:return []
    weights=[max(1,sum(c.isalnum() for c in t))**.7 for t in tokens]
    total=sum(weights);cursor=start;result=[]
    for token,weight in zip(tokens,weights):
        finish=cursor+(end-start)*weight/total
        result.append({'text':token,'start':cursor,'end':finish});cursor=finish
    return result
