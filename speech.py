"""Offline Windows speech synthesis with sentence-timed SRT output."""
from __future__ import annotations

import json
import hashlib
import array
import math
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

from engine import CREATE_FLAGS, Cancelled, HU_VOICES
from speech_timing import estimated_words

ROOT = Path(__file__).resolve().parent
# Voices removed from the workflow catalog: the picker, the AI voice rotation and the
# random pool only offer the remaining entries. Direct requests for an excluded voice
# fall back to the default voice with a notice instead of failing.
VOICE_EXCLUDE: set[str] = {
    'kokoro:af_bella',
    'kokoro:af_heart',
    'kokoro:am_michael',
    'piper:en_US-joe-medium',
    'Microsoft Zira Desktop',
    'Microsoft Huihui Desktop',
    'edge:en-US-EmmaMultilingualNeural',
    'edge:en-US-AriaNeural',
    'edge:en-US-MichelleNeural',
    'edge:en-US-AnaNeural',
    'edge:en-US-GuyNeural',
    'edge:en-US-RogerNeural',
}
# Edge neural voices tuned for US UGC / product-video delivery.
# Fields: Azure voice id, gender, catalog label, extra pace %, extra pitch Hz.
# The pace/pitch offsets are the "口播" part: they lift the default Edge voice into the
# faster, slightly brighter register real short-form product narration uses.
EDGE_VOICES: list[tuple[str, str, str, int, int]] = [
    ('en-US-AvaMultilingualNeural', 'Female', 'Ava · 分享口播女声（自然亲和）', 3, 0),
    ('en-US-AndrewMultilingualNeural', 'Male', 'Andrew · 真诚口播男声', 4, 0),
    ('en-US-BrianMultilingualNeural', 'Male', 'Brian · 随性 UGC 男声（口语感强）', 8, 1),
    ('hu-HU-NoemiNeural', 'Female', 'Noémi · 匈牙利语女声', 0, 0),
    ('hu-HU-TamasNeural', 'Male', 'Tamás · 匈牙利语男声', 0, 0),
]
ENGLISH_WORKBENCH_VOICES=tuple('edge:'+identity for identity,*_ in EDGE_VOICES if identity.startswith('en-US-'))
DEFAULT_ENGLISH_VOICE=ENGLISH_WORKBENCH_VOICES[0]
CASEY_VOICE='clone:Casey'
FIXED_ENGLISH_VOICES=ENGLISH_WORKBENCH_VOICES+(CASEY_VOICE,)
WORKBENCH_VOICES=frozenset(FIXED_ENGLISH_VOICES+HU_VOICES)
_voice_cache = None
_voice_stamp = 0
_voice_lock = threading.Lock()

# Local IndexTTS2 reference synthesis. Only explicit profiles appear in the picker.
CLONE_DIR = ROOT/'models'/'cloned-voices'
CLONE_ROOT = Path(os.environ.get('MIXCUT_INDEXTTS_DIR') or (ROOT/'index-tts2'))
_clone_default = CLONE_ROOT/'.venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
CLONE_PYTHON = Path(os.environ.get('MIXCUT_INDEXTTS_PYTHON') or _clone_default)
_clone_lock = threading.Lock()
_clone_state = {'process': None, 'queue': None}


def clone_available():
    return CLONE_PYTHON.is_file() and CLONE_DIR.is_dir() and any(CLONE_DIR.glob('*.wav'))


def _clone_reader(process, target):
    for line in process.stdout:
        target.put(line)
    target.put(None)


def _clone_process():
    state = _clone_state
    if state['process'] is not None and state['process'].poll() is None:
        return state['process']
    target = queue.Queue()
    process = subprocess.Popen([str(CLONE_PYTHON), '-X', 'utf8', str(ROOT/'clone_worker.py'), '--serve'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, encoding='utf-8', creationflags=CREATE_FLAGS,
                               env={**os.environ, 'MIXCUT_INDEXTTS_DIR': str(CLONE_ROOT.resolve())})
    threading.Thread(target=_clone_reader, args=(process, target), daemon=True).start()
    state.update({'process': process, 'queue': target})
    return process


def _reset_clone_process(process):
    """Discard the old worker and its response queue after cancellation or timeout."""
    if process.poll() is None:
        process.kill()
    process.wait(timeout=5)
    process.stdin.close()
    _clone_state.update({'process': None, 'queue': None})


def clone_synthesize(reference, text, output, timeout=900, stop=None):
    """Clone `reference` (a short clean speech clip) into `text`; first call loads the model."""
    with _clone_lock:
        if stop is not None and stop.is_set():raise Cancelled()
        process = _clone_process()
        process.stdin.write(json.dumps({'spk': str(reference), 'text': text, 'out': str(output)}, ensure_ascii=False) + '\n')
        process.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            if stop is not None and stop.is_set():
                _reset_clone_process(process)
                raise Cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _reset_clone_process(process)
                raise ValueError('本机配音超时，请缩短台词、导入旁白或改用联网音色。')
            try:
                line = _clone_state['queue'].get(timeout=min(.25,remaining) if stop is not None else remaining)
            except queue.Empty:
                continue
            if line is None:
                raise ValueError('克隆音色服务已退出，请重启工作流后重试。')
            line = line.strip()
            if not line.startswith('{'):
                continue  # engine log lines are not part of the protocol
            try:
                result = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not result.get('ok'):
                raise ValueError('克隆配音失败：' + str(result.get('error'))[:300])
            return result


def estimate_cues(text, duration):
    """Sentence-level cues with proportional timing (the clone has no word boundaries)."""
    pieces = [piece.strip() for piece in re.split(r'(?<=[.!?])\s+', text) if piece.strip()] or [text]
    total = sum(len(piece) for piece in pieces) or 1
    cues = []
    cursor = 0.0
    for piece in pieces:
        span = duration*len(piece)/total
        cues.append({'start': round(cursor, 4), 'end': round(min(duration, cursor+span), 4), 'text': piece})
        cursor += span
    return cues


def _powershell():
    path = Path(os.environ.get('WINDIR', 'C:/Windows'))/'System32'/'WindowsPowerShell'/'v1.0'/'powershell.exe'
    if os.name != 'nt' or not path.is_file():
        raise ValueError('本机配音目前需要 Windows 和已安装的系统语音。仍可导入已有配音文件。')
    return str(path)


def _invoke(payload, timeout=180, stop=None):
    with tempfile.TemporaryDirectory(prefix='mixcut-speech-') as temporary:
        request = Path(temporary)/'request.json'
        request.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        if str(payload.get('voice', '')).startswith('edge:'):
            command = [sys.executable, str(ROOT/'online_worker.py'), str(request)]
        elif str(payload.get('voice', '')).startswith('kokoro:'):
            command = [sys.executable, str(ROOT/'natural_worker.py'), str(request)]
        elif str(payload.get('voice', '')).startswith('piper:'):
            command = [sys.executable, str(ROOT/'piper_worker.py'), str(request)]
        else:
            command = [_powershell(), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                       '-File', str(ROOT/'speech.ps1'), '-RequestFile', str(request)]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=CREATE_FLAGS)
        deadline = time.monotonic()+timeout
        try:
            while True:
                if stop is not None and stop.is_set():
                    raise Cancelled()
                if time.monotonic() >= deadline:
                    raise ValueError('配音生成超时，请缩短文案后重试。')
                try:
                    stdout, stderr = process.communicate(timeout=.15)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
    if process.returncode:
        error = stderr.decode('utf-8', 'replace')[-800:]
        raise ValueError('本机语音生成失败：'+error)
    return json.loads(stdout.decode('utf-8-sig'))


def voices():
    global _voice_cache, _voice_stamp
    with _voice_lock:
        if _voice_cache is not None and time.monotonic()-_voice_stamp < 120:
            return _voice_cache
        try:
            result = _invoke({'action': 'voices'}, timeout=25)
            items = result if isinstance(result, list) else [result]
            available = []
            for item in items:
                language = '中文' if item['culture'].startswith('zh') else '美式英语' if item['culture']=='en-US' else item['culture']
                gender = '女声' if item['gender'] == 'Female' else '男声' if item['gender'] == 'Male' else '语音'
                name = item['id'].replace('Microsoft ', '').replace(' Desktop', '')
                available.append({**item, 'label': f'{language}{gender} · {name}（本机）'})
            value = {'available': bool(available), 'engine': 'windows-speech', 'voices': available,
                     'message': '' if available else '未检测到系统语音，请安装 Windows 语言语音包。'}
        except (ValueError, OSError, subprocess.TimeoutExpired) as error:
            value = {'available': False, 'engine': 'windows-speech', 'voices': [], 'message': str(error)}
        neural_ready = False
        if (ROOT/'models'/'en_US-joe-medium.onnx').is_file() and (ROOT/'voice-runtime'/'piper').is_dir():
            try:
                check = subprocess.run([sys.executable, str(ROOT/'piper_worker.py'), '--check'],
                                       capture_output=True, timeout=25, creationflags=CREATE_FLAGS)
                neural_ready = check.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                pass
        if neural_ready:
            value['voices'].append({'id': 'piper:en_US-joe-medium', 'culture': 'en-US', 'gender': 'Male',
                                    'label': '美式英语男声 · Joe（本地 AI）'})
        if (ROOT/'natural-runtime/kokoro_onnx').is_dir() and (ROOT/'models/kokoro-v1.0.onnx').is_file():
            for identity,gender,label in [('af_heart','Female','Heart · 柔和自然女声'),('af_bella','Female','Bella · 明亮女声'),('am_michael','Male','Michael · 自然男声')]:
                value['voices'].append({'id':'kokoro:'+identity,'culture':'en-US','gender':gender,'label':label+'（免费本地神经）','online':False})
        if (ROOT/'online-runtime/edge_tts').is_dir():
            for identity,gender,label,pace,pitch in EDGE_VOICES:
                value['voices'].append({'id':'edge:'+identity,'culture':identity[:5],'gender':gender,
                                        'label':label+'（免费联网神经）','online':True,
                                        'preset':{'pace':pace,'pitch':pitch}})
        edge_order={('edge:'+item[0]):index for index,item in enumerate(EDGE_VOICES)}
        if CLONE_PYTHON.is_file() and (CLONE_DIR/'Casey.wav').is_file():
            value['voices'].append({'id':CASEY_VOICE,'culture':'en-US','gender':'Female',
                                    'label':'Casey · 原创美式女声（本地 · 较慢）','online':False,
                                    'cloned':True,'requires_fixed_selection':True})
        value['voices'].sort(key=lambda item: (0 if item['id'] in edge_order else 1,
                                               edge_order.get(item['id'],999),
                                               not item['id'].startswith('edge:'),item['culture']!='en-US',
                                               item['gender']!='Female', item['id']))
        # Only the three network presets and Casey can appear in English.
        # Hungarian has its own picker; other local voices are not auto-added.
        value['voices']=[item for item in value['voices'] if item['id'] in WORKBENCH_VOICES]
        value['available'] = bool(value['voices'])
        value['default_voice'] = next((item['id'] for item in value['voices']
                                       if item['id'] in ENGLISH_WORKBENCH_VOICES),'')
        if value['available']:
            value['message'] = ''
        else:
            value['message']='未检测到工作台联网配音组件，可导入已有配音音频。'
        _voice_cache, _voice_stamp = value, time.monotonic()
        return value


def split_text(text):
    pieces = re.split(r'(?<=[。！？!?])\s*|(?<=\.)\s+|\n+', text)
    output = []
    for piece in pieces:
        piece = piece.strip()
        while len(piece) > 64:
            stop = max(piece.rfind(mark, 16, 65) for mark in ('，', ',', '；', ';', ' '))
            stop = stop+1 if stop >= 16 else 64
            part = piece[:stop].strip()
            if any(c.isalnum() for c in part):
                output.append(part)
            piece = piece[stop:].strip()
        if any(c.isalnum() for c in piece):
            output.append(piece)
    return output


def resolve_voice(text, voice):
    catalog = voices()
    if not catalog['available']:
        raise ValueError(catalog['message'])
    requested = voice or catalog['default_voice']
    if not requested:
        raise ValueError('默认联网音色不可用，请手动选择 Casey，或导入已有配音。')
    selected = next((v for v in catalog['voices'] if v['id'] == requested), None)
    if requested==CASEY_VOICE and selected is None:
        raise ValueError('Casey 本机音色不可用，请检查音色文件和 IndexTTS2；未切换为其他音色。')
    if requested in HU_VOICES:
        if selected is None:raise ValueError('匈牙利语联网配音不可用，请检查语音组件或导入配音。未改用英语。')
        # Latin characters do not imply English. Respect an explicit Hungarian voice.
        return requested, ''
    notes = []
    if selected is None:
        # Removed catalog entries (excluded voices, deleted clone references) fall back
        # instead of breaking an older task that still points at them.
        if requested not in VOICE_EXCLUDE and not requested.startswith(('clone:','Microsoft ')):
            raise ValueError('所选音色在本机不可用，请刷新音色列表。')
        selected = next((v for v in catalog['voices'] if v['id'] == catalog['default_voice']),None)
        if selected is None:raise ValueError('所选音色已停用，默认联网音色也不可用，请手动选择音色。')
        notes.append('所选音色已停用，自动改用'+selected['label'])
    latin = len(re.findall(r'[A-Za-z]', text))
    chinese = len(re.findall(r'[\u4e00-\u9fff]', text))
    language = 'en' if latin and not chinese else 'zh' if chinese and not latin else None
    if language and not selected['culture'].startswith(language):
        compatible = [v for v in catalog['voices'] if v['culture'].startswith(language)]
        if compatible:
            selected = next((v for v in compatible if v['gender'] == selected['gender']), compatible[0])
            notes.append('已按文案语言自动切换为'+selected['label'])
    return selected['id'], '；'.join(notes)


def speech_key(text, voice, rate, delivery='friendly'):
    resolved, _ = resolve_voice(text, voice)
    preset = next(((item[3], item[4]) for item in EDGE_VOICES if 'edge:' + item[0] == resolved), None)
    version='speech-hu-conversational-v1' if resolved in HU_VOICES else 'speech-v4'
    if resolved==CASEY_VOICE:
        version='casey-indextts2-v1'
        rate,delivery=0,'friendly'  # the reference controls the performance
    value = json.dumps([version, text.strip(), resolved, int(rate), delivery, preset], ensure_ascii=False)
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def srt_time(seconds):
    milliseconds = round(seconds*1000)
    hours, milliseconds = divmod(milliseconds, 3600000)
    minutes, milliseconds = divmod(milliseconds, 60000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}'


def synthesize(text, voice, rate, output, subtitle, stop=None, delivery='friendly'):
    if not isinstance(text, str) or not text.strip():
        raise ValueError('请先输入配音文案。')
    text = text.strip()
    if len(text) > 3000:
        raise ValueError('单次配音最多 3000 字，请拆分较长文案。')
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate != int(rate) or not -5 <= rate <= 5:
        raise ValueError('配音语速须为 -5 至 5 的整数。')
    pieces = split_text(text)
    if not pieces:
        raise ValueError('文案中没有可朗读内容。')
    requested_voice = voice
    voice, reason = resolve_voice(text, voice)
    output, subtitle = Path(output), Path(subtitle)
    if delivery not in ('friendly','lively','calm'):
        raise ValueError('朗读节奏无效。')
    if voice.startswith('clone:'):
        reference = CLONE_DIR/(voice.split(':',1)[1]+'.wav')
        if not reference.is_file():
            raise ValueError('克隆音色的参考音频不存在，请重新导入。')
        if not CLONE_PYTHON.is_file():
            raise ValueError('本机克隆引擎不可用，请检查 IndexTTS2 安装。')
        if voice==CASEY_VOICE:
            rate,delivery=0,'friendly'
        result = clone_synthesize(reference, text, output,stop=stop)
        duration = result['duration']
        cues = estimate_cues(text, duration)
        subtitle.write_text('\n\n'.join(f'{index+1}\n{srt_time(cue["start"])} --> {srt_time(cue["end"])}\n{cue["text"]}'
                                        for index, cue in enumerate(cues))+'\n', encoding='utf-8')
        return {'duration': duration, 'cues': len(cues), 'voice': voice, 'requested_voice': requested_voice,
                'voice_notice': reason, 'rate': int(rate), 'delivery': delivery, 'engine': 'indextts2-clone',
                'timing_method': 'estimated-word-duration', 'seconds': result.get('seconds'),
                'words': [word for cue in cues for word in estimated_words(cue['text'], cue['start'], cue['end'])],
                'fingerprint': speech_key(text, voice, rate, delivery)}
    if voice.startswith(('edge:','kokoro:')):
        # Neural engines get the full text, preserving context and sentence intonation.
        spoken = re.sub(r'["“”]', '', text)
        spoken = re.sub(r'(?<=[.!?])(?=[^\W\d_])',' ',spoken)
        payload={'voice':voice,'text':spoken,'rate':int(rate),'delivery':delivery,'output':str(output)}
        preset=next(({'pace':item[3],'pitch':item[4]} for item in EDGE_VOICES if 'edge:'+item[0]==voice),None)
        if preset:payload.update(preset)
        result=_invoke(payload,stop=stop)
        with wave.open(str(output),'rb') as source:
            samples=array.array('h',source.readframes(source.getnframes()))
            duration=len(samples)/source.getframerate()
        if not samples or not any(samples):raise ValueError('神经配音未生成可用声音，请重试或更换音色。')
        if duration>599:raise ValueError('配音超过 10 分钟，请缩短文案。')
        cues=result.pop('cues_data')
        subtitle.write_text('\n\n'.join(f'{i+1}\n{srt_time(c["start"])} --> {srt_time(c["end"])}\n{c["text"]}' for i,c in enumerate(cues))+'\n',encoding='utf-8')
        return {**result,'duration':duration,'cues':len(cues),'voice':voice,'requested_voice':requested_voice,
                'voice_notice':reason,'rate':int(rate),'delivery':delivery,'engine':'edge-neural' if voice.startswith('edge:') else 'kokoro',
                'fingerprint':speech_key(text,voice,rate,delivery)}
    cues = []
    with tempfile.TemporaryDirectory(prefix='speech-parts-', dir=output.parent) as temporary:
        segments = [{'text': piece, 'path': str(Path(temporary)/f'{index:04d}.wav')}
                    for index, piece in enumerate(pieces)]
        _invoke({'action': 'synthesize', 'voice': voice, 'rate': int(rate), 'segments': segments}, stop=stop)
        frame_cursor = 0
        with wave.open(segments[0]['path'], 'rb') as first:
            sample_rate = first.getframerate()
        with wave.open(str(output), 'wb') as target:
            target.setnchannels(1)
            target.setsampwidth(2)
            target.setframerate(sample_rate)
            for index, segment in enumerate(segments):
                if stop is not None and stop.is_set():
                    raise Cancelled()
                with wave.open(segment['path'], 'rb') as source:
                    if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, sample_rate):
                        raise ValueError('系统语音输出格式异常。')
                    count = source.getnframes()
                    samples = source.readframes(count)
                    if not count:
                        raise ValueError(f'第 {index+1} 段旁白未生成声音，请检查该段文字或更换音色。')
                    values = array.array('h', samples)
                    if not any(values):
                        raise ValueError(f'第 {index+1} 段旁白为静音，请更换音色后重试。')
                start = frame_cursor/sample_rate
                target.writeframes(samples)
                frame_cursor += count
                cues.append({'start': start, 'end': frame_cursor/sample_rate, 'text': segment['text']})
                if index < len(segments)-1:
                    pause = round(sample_rate*.08)
                    target.writeframes(b'\x00\x00'*pause)
                    frame_cursor += pause
        duration = frame_cursor/sample_rate
        if duration > 599:
            output.unlink(missing_ok=True)
            raise ValueError('配音超过 10 分钟，请缩短文案或提高语速。')
        subtitle.write_text('\n\n'.join(f'{index+1}\n{srt_time(cue["start"])} --> {srt_time(cue["end"])}\n{cue["text"]}'
                                         for index, cue in enumerate(cues))+'\n', encoding='utf-8')
    return {'voice': voice, 'requested_voice': requested_voice, 'voice_notice': reason,
            'fingerprint': speech_key(text, voice, rate, delivery),
            'delivery':delivery,'timing_method':'estimated-word-duration',
            'words':[word for cue in cues for word in estimated_words(cue['text'],cue['start'],cue['end'])],
            'rate': int(rate), 'duration': duration, 'cues': len(cues),
            'engine': 'piper' if voice.startswith('piper:') else 'windows-speech'}
