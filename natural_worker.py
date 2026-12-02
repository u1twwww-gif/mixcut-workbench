"""Free offline Kokoro neural voices with full-sentence prosody."""
import json,sys,wave,re
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'natural-runtime'))
import numpy as np
from kokoro_onnx import Kokoro
from speech_timing import estimated_words,group_words

def run(request):
    voice=request['voice'].removeprefix('kokoro:')
    if voice not in ('af_heart','af_bella','am_michael'):raise ValueError('Unsupported local voice')
    model=Kokoro(str(ROOT/'models/kokoro-v1.0.onnx'),str(ROOT/'models/voices-v1.0.bin'))
    speed={'friendly':1.03,'lively':1.08,'calm':1.0}[request.get('delivery','friendly')]+int(request.get('rate',0))*.08
    pieces=re.split(r'(?<=[.!?])\s+',request['text'])
    cursor=0;words=[]
    with wave.open(request['output'],'wb') as f:
        f.setnchannels(1);f.setsampwidth(2);f.setframerate(24000)
        for piece in pieces:
            if not any(c.isalnum() for c in piece):continue
            audio,sr=model.create(piece,voice=voice,speed=speed,lang='en-us',trim=True)
            pcm=np.clip(audio*32767,-32768,32767).astype('<i2')
            duration=len(pcm)/sr
            words.extend(estimated_words(piece,cursor,cursor+duration))
            f.writeframes(pcm.tobytes());f.writeframes(b'\x00\x00'*round(sr*.15));cursor+=duration+.15
    return {'duration':cursor,'words':words,'timing_method':'estimated-word-duration','cues_data':group_words(words)}

if __name__=='__main__':
    if sys.argv[1]=='--check':print(json.dumps({'ok':True}))
    else:print(json.dumps(run(json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))),ensure_ascii=True))
