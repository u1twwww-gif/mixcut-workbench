"""Free Edge neural speech. Only narration text is sent to Microsoft's service."""
import asyncio,json,re,sys,subprocess,tempfile,wave
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'online-runtime'))
import edge_tts
from speech_timing import group_words,restore_punctuation
from engine import binary,CREATE_FLAGS,HU_VOICES

async def speak(text,voice,pace,pitch,output):
    pace=max(-50,min(80,pace))
    pitch=max(-50,min(50,pitch))
    mp3=output.with_suffix('.mp3')
    words=[]
    try:
        for attempt in range(2):
            words=[]
            try:
                speech=edge_tts.Communicate(text,voice,rate=f'{pace:+d}%',pitch=f'{pitch:+d}Hz',
                                             boundary='WordBoundary',connect_timeout=15,receive_timeout=45)
                with mp3.open('wb') as f:
                    async for chunk in speech.stream():
                        if chunk['type']=='audio':f.write(chunk['data'])
                        elif chunk['type']=='WordBoundary':
                            words.append({'text':chunk['text'],'start':chunk['offset']/1e7,
                                          'end':(chunk['offset']+chunk['duration'])/1e7})
                break
            except Exception:
                if attempt:raise
                await asyncio.sleep(.5)
        if not words or mp3.stat().st_size<1000:raise ValueError('Online service returned no speech or word timings')
        result=subprocess.run([binary('ffmpeg'),'-v','error','-y','-i',str(mp3),'-ar','24000','-ac','1',
                               '-c:a','pcm_s16le',str(output)],capture_output=True,timeout=30,creationflags=CREATE_FLAGS)
        if result.returncode:raise ValueError('Speech audio conversion failed')
        with wave.open(str(output),'rb') as f:duration=f.getnframes()/f.getframerate()
        for word in words:
            word['start']=max(0,min(word['start'],duration-.001))
            word['end']=max(word['start']+.001,min(word['end'],duration))
        words=restore_punctuation(text,words)
        return {'words':words,'timing_method':'service-word-boundary','duration':duration,'cues_data':group_words(words)}
    finally:mp3.unlink(missing_ok=True)


def hungarian_chunks(text):
    # Keep several connecting sentences together. Only separate phrasing at
    # strong stops, not words or commas like a sentence-by-sentence robot.
    if len(text.split())<=30:return [text]
    sentences=re.split(r'(?<=[.!?…])\s+(?=[^\W\d_])',text.strip())
    chunks=[];current=''
    for sentence in sentences:
        previous=(current.split() or [''])[-1].casefold()
        abbreviation=previous in ('pl.','kb.','stb.','ill.','dr.','ún.') or bool(re.fullmatch(r'[^\W\d_]\.',previous))
        if current and not abbreviation and len(current.split())>=16 and len((current+' '+sentence).split())>31:
            chunks.append(current);current=''
        current=(current+' '+sentence).strip()
    if current:
        if chunks and len(current.split())<7:chunks[-1]+=' '+current
        else:chunks.append(current)
    return chunks


async def run(request):
    voice=request['voice'].removeprefix('edge:')
    hu=request['voice'] in HU_VOICES
    if not re.fullmatch(r'en-US-[A-Za-z]+Neural',voice) and not hu:
        raise ValueError('Unsupported online voice')
    delivery=request.get('delivery','friendly')
    rates={'friendly':0,'lively':5,'calm':-3} if hu else {'friendly':3,'lively':8,'calm':0}
    pace=rates[delivery]+int(request.get('rate',0))*8+int(request.get('pace',0))
    pitch=int(request.get('pitch',0))+(1 if delivery=='lively' else 0)
    output=Path(request['output']);text=request['text']
    if not hu:return await speak(text,voice,pace,pitch,output)
    chunks=hungarian_chunks(text)
    if len(chunks)==1:
        result=await speak(chunks[0],voice,pace,pitch,output)
        return {**result,'delivery_profile':'hu-conversational-v1','phrase_count':1}
    frames=0;words=[];rate=24000
    with tempfile.TemporaryDirectory(prefix='speech-phrases-',dir=output.parent) as folder:
        with wave.open(str(output),'wb') as final:
            final.setparams((1,2,rate,0,'NONE','not compressed'))
            for index,part in enumerate(chunks):
                chunk_path=Path(folder)/f'{index}.wav'
                # A slightly livelier opening, neutral demonstration, softer close.
                step=2 if index==0 else -2 if index==len(chunks)-1 else 0
                info=await speak(part,voice,pace+step,pitch+(1 if index==0 else 0),chunk_path)
                offset=frames/rate
                words.extend({**word,'start':word['start']+offset,'end':word['end']+offset}
                             for word in info['words'])
                with wave.open(str(chunk_path),'rb') as source:
                    count=source.getnframes();final.writeframesraw(source.readframes(count));frames+=count
                if index<len(chunks)-1:
                    desired=.18 if part.rstrip().endswith(('?','!','…')) else .13
                    tail=max(0,info['duration']-info['words'][-1]['end'])
                    pause=round(rate*max(0,desired-tail))
                    final.writeframesraw(b'\0\0'*pause);frames+=pause
    return {'words':words,'timing_method':'service-word-boundary','duration':frames/rate,
            'cues_data':group_words(words),'delivery_profile':'hu-conversational-v1','phrase_count':len(chunks)}

if __name__=='__main__':
    if sys.argv[1]=='--check':print(json.dumps({'ok':True}))
    else:
        request=json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
        try:print(json.dumps(asyncio.run(run(request)),ensure_ascii=True))
        except Exception as e:
            # Avoid logging user text or service messages containing it.
            print('Free online speech unavailable ('+type(e).__name__+'). Check connection or select a local neural voice.',file=sys.stderr)
            sys.exit(1)
