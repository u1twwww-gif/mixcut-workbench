"""Local pitch-preserving alignment of short AI narration to the target duration."""
import json,subprocess
from pathlib import Path
from engine import binary,probe,CREATE_FLAGS,Cancelled
from captions import parse_srt
from speech import srt_time


def retime(source,source_subtitle,output,subtitle,target,metadata,stop):
    original=probe(source)['duration'];desired=max(.25,target-.15)
    # Short narration is slowed down, long narration is sped up; the trailing atrim
    # keeps the track at exactly the requested target so the output length is fixed.
    if metadata.get('delivery_profile')=='hu-conversational-v1':
        ratio=original/desired
        if ratio>1.35:
            raise ValueError('匈牙利语旁白比成片长太多。请缩短台词或延长成片，再生成；没有截掉后半句。')
        tempo=max(.97,ratio)
    else:
        tempo=max(.75,min(1.6,original/desired))
    command=[binary('ffmpeg'),'-v','error','-y','-i',str(source),'-af',f'atempo={tempo:.10f},apad,atrim=duration={desired:.6f}',
             '-ar','24000','-ac','1','-c:a','pcm_s16le',str(output)]
    process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=CREATE_FLAGS)
    try:
        while True:
            if stop.is_set():raise Cancelled()
            try:_,error=process.communicate(timeout=.15);break
            except subprocess.TimeoutExpired:continue
        if process.returncode:raise ValueError('旁白时长对齐失败，原始音频已保留。')
    finally:
        if process.poll() is None:process.kill();process.communicate()
    cues=parse_srt(Path(source_subtitle).read_text(encoding='utf-8-sig'))
    Path(subtitle).write_text('\n\n'.join(f'{i+1}\n{srt_time(c["start"]/tempo)} --> {srt_time(min(desired,c["end"]/tempo))}\n{c["text"]}' for i,c in enumerate(cues))+'\n',encoding='utf-8')
    result=json.loads(json.dumps(metadata));words=result.get('words',[])
    for word in words:
        word['start']=round(word['start']/tempo,6);word['end']=round(min(desired,word['end']/tempo),6)
    result.update(duration=probe(output)['duration'],source_duration=original,tempo=tempo,target_duration=target,
                  timing_method=result.get('timing_method','estimated-word-duration')+'-time-scaled',duration_alignment='local-atempo-preserve-pitch')
    return result
