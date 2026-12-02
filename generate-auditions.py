"""Opt-in generation of local preview files. No task data is read."""
from html import escape
from pathlib import Path
from shutil import copyfile
import tempfile
import wave

from speech import ENGLISH_WORKBENCH_VOICES, CASEY_VOICE, synthesize, voices
from engine import HU_VOICES

root=Path(__file__).resolve().parent
out=root/'voice-audition'
out.mkdir(exist_ok=True)
casey=out/'casey.mp3'
copyfile(root/'voice-demo/Casey-preview.mp3',casey)
en="Okay, this is actually pretty clever. Just toss in your veggies, close the basket, and give it a roll. That's it. No more chasing mushrooms around the grill."
hu="Ez tényleg ötletes. Tedd bele a zöldségeket, zárd le a kosarat, és fordítsd meg. Ennyi az egész."
catalog={v['id']:v for v in voices()['voices']}
results=[('Casey · 原创美式女声（本地预置试听）',casey.name)]
failures=[]
for identity in ENGLISH_WORKBENCH_VOICES+HU_VOICES:
    if identity not in catalog:
        failures.append(identity+'：联网语音组件不可用')
        continue
    voice=catalog[identity]
    suffix=identity.partition(':')[2]
    output=out/(suffix+'.wav')
    print('Preparing',suffix,flush=True)
    try:
        if not output.is_file():
            with tempfile.TemporaryDirectory(prefix='mixcut-demo-',dir=out) as tmp:
                sample=Path(tmp)/'sample.wav'
                result=synthesize(hu if voice['culture']=='hu-HU' else en,identity,0,sample,
                                  Path(tmp)/'demo.srt',delivery='friendly')
                if result['voice']!=identity:raise ValueError('Unexpected fallback voice')
                with wave.open(str(sample),'rb') as source:
                    if source.getnframes()<1000:raise ValueError('Empty audio')
                sample.replace(output)
        results.append((voice['label'],output.name))
    except (OSError,ValueError,RuntimeError) as error:
        print('Unavailable:',suffix,flush=True)
        failures.append(voice['label']+'：联网预览失败，可稍后再次生成')
cards=''.join(f'<section><h2>{escape(label)}</h2><audio controls preload="none" src="{file}"></audio></section>'
              for label,file in results)
status=''.join(f'<li>{escape(e)}</li>' for e in failures)
page=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>混剪工坊 · 音色试听</title><style>body{{max-width:740px;margin:35px auto;background:#f7f5fd;color:#272334;padding:0 16px;font:16px/1.6 system-ui}}section{{padding:12px 18px;margin:12px 0;background:white;border:1px solid #e6dff0;border-radius:13px}}h2{{font-size:16px}}audio{{width:100%}}</style>
<h1>混剪工坊 · 音色试听</h1><p>样例由本机生成或随包提供。已生成文件可离线重放。</p><ul>{status}</ul>{cards}
<script>document.addEventListener('play',e=>{{for(const a of document.querySelectorAll('audio'))if(a!==e.target)a.pause()}},true)</script></html>'''
temp=out/'index.next'
temp.write_text(page,encoding='utf-8')
temp.replace(out/'index.html')
print(f'{len(results)} playable sample(s), {len(failures)} unavailable; see voice-audition/index.html.')
