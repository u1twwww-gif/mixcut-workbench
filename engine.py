"""Deterministic planning and local FFmpeg video rendering. No network dependencies."""
from __future__ import annotations

import json
import math
import os
import random
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from captions import create_track, emoji_filters, validate_caption_config
from ai_director import SCRIPT_LANGUAGES, validate_story, request_key

HU_VOICES=('edge:hu-HU-NoemiNeural','edge:hu-HU-TamasNeural')

VIDEO_EXT = {'.mp4', '.mov', '.mkv', '.webm', '.avi', '.m4v', '.mts', '.m2ts'}
IMAGE_EXT = {'.jpg', '.jpeg', '.png', '.webp', '.bmp'}
AUDIO_EXT = {'.mp3', '.wav', '.m4a', '.aac', '.ogg', '.flac', '.opus'}
SIZES = {'9:16': (9, 16), '16:9': (16, 9), '1:1': (1, 1), '4:5': (4, 5)}
CREATE_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0


class Cancelled(Exception):
    pass


def binary(name):
    configured = os.environ.get('MIXCUT_' + name.upper())
    found = configured or shutil.which(name) or shutil.which(str(Path(__file__).parent/'bin'/name))
    if not found:
        raise ValueError(f'未找到 {name}，请安装 FFmpeg 并加入 PATH。')
    return found


def probe(path):
    result = subprocess.run([binary('ffprobe'), '-v', 'error', '-show_format', '-show_streams',
                             '-of', 'json', str(path)], capture_output=True, timeout=60,
                            creationflags=CREATE_FLAGS)
    if result.returncode:
        raise ValueError('媒体无法读取：' + result.stderr.decode('utf-8', 'replace')[-600:])
    info = json.loads(result.stdout)
    streams = info.get('streams', [])
    video = next((s for s in streams if s['codec_type'] == 'video'), {})
    audio = next((s for s in streams if s['codec_type'] == 'audio'), {})
    duration = float(info.get('format', {}).get('duration') or video.get('duration') or audio.get('duration') or 0)
    video_duration=float(video.get('duration') or duration) if video else 0
    return {'duration': duration, 'video_duration':video_duration,'video_frames':int(video.get('nb_frames') or 0),'width': video.get('width', 0), 'height': video.get('height', 0),
            'has_audio': bool(audio), 'has_video': bool(video), 'codec': video.get('codec_name', '')}


def validate_srt(path):
    content = Path(path).read_bytes()
    if len(content) > 5 * 1024 * 1024:
        raise ValueError('SRT 字幕最大 5 MB。')
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError('字幕请使用 UTF-8 或 GBK 编码。')
    pattern = r'(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})'
    matches = list(re.finditer(pattern, text))
    if not matches:
        raise ValueError('未找到有效的 SRT 时间轴。')
    previous = -1
    for match in matches:
        values = list(map(int, match.groups()))
        start = values[0]*3600 + values[1]*60 + values[2] + values[3]/1000
        end = values[4]*3600 + values[5]*60 + values[6] + values[7]/1000
        if end <= start or start < previous or any(values[i] >= 60 for i in (1, 2, 5, 6)):
            raise ValueError('字幕时间轴需递增，结束时间须大于开始时间。')
        previous = start
    return text


def number(config, name, default, low, high, integer=False):
    try:
        value = float(config.get(name, default))
    except (TypeError, ValueError):
        raise ValueError(f'{name} 必须是数字。')
    if not math.isfinite(value) or not low <= value <= high or (integer and value != int(value)):
        raise ValueError(f'{name} 范围为 {low}–{high}。')
    return int(value) if integer else value


def validate_config(config, assets):
    if not isinstance(config, dict):
        raise ValueError('任务设置格式错误。')
    known = {a['id']: a for a in assets}
    ids = config.get('asset_ids', [])
    if not isinstance(ids, list) or len(ids) > 500 or len(set(ids)) != len(ids):
        raise ValueError('素材列表无效或超过 500 个。')
    if any(i not in known or known[i]['kind'] not in ('video', 'image') for i in ids):
        raise ValueError('选中的视频或图片素材不存在。')
    roles = config.get('roles', {})
    if not isinstance(roles, dict) or any(role not in ('head', 'body', 'tail') for role in roles.values()):
        raise ValueError('素材角色无效。')
    clean = {'asset_ids': ids, 'roles': {i: roles.get(i, 'body') for i in ids},
             'count': number(config, 'count', 3, 1, 100, True),
             'duration': number(config, 'duration', 20, 3, 600),
             'clip_duration': number(config, 'clip_duration', 3, 1, 30),
             'speed': number(config, 'speed', 1, .5, 2),
             'resolution': number(config, 'resolution', 720, 360, 1080, True),
             'fps': number(config, 'fps', 30, 24, 30, True),
             'seed': number(config, 'seed', 42, 0, 2147483647, True),
             'source_volume': number(config, 'source_volume', 0, 0, 1),
             'bgm_volume': number(config, 'bgm_volume', .2, 0, 1),
             'voice_volume': number(config, 'voice_volume', 1, 0, 2),
             'title': str(config.get('title') or '')[:120],
             'subtitle_size': number(config, 'subtitle_size', 20, 12, 48, True)}
    for name, choices, default in [('ratio', SIZES, '9:16'), ('fit', ('crop', 'pad'), 'crop'),
                                   ('mode', ('random', 'sequence','ai'), 'random'),
                                   ('transition', ('none', 'fade', 'slideleft'), 'none')]:
        value = config.get(name, default)
        if value not in choices:
            raise ValueError(f'{name} 设置不支持。')
        clean[name] = value
    # Legacy fade/slide settings remain readable, but all new renders are pure cuts.
    clean['transition']='none'
    for name, kind in [('bgm_id', 'audio'), ('voice_id', 'audio'), ('subtitle_id', 'subtitle')]:
        value = config.get(name) or None
        if value and (value not in known or known[value]['kind'] != kind):
            raise ValueError(f'{name} 对应文件不存在或类型错误。')
        clean[name] = value
    narration = config.get('narration') or {}
    if not isinstance(narration, dict):
        raise ValueError('配音设置格式错误。')
    text = narration.get('text', '')
    voice = narration.get('voice', '')
    if not isinstance(text, str) or len(text) > 3000 or not isinstance(voice, str) or len(voice) > 200:
        raise ValueError('配音文案最多 3000 字，音色设置须为文本。')
    clean['narration'] = {'text': text, 'voice': voice, 'rate': number(narration, 'rate', 0, -5, 5, True),
                          'fit_duration': narration.get('fit_duration', True) is True,
                          'apply_subtitle': narration.get('apply_subtitle', True) is True,
                          'variant_scripts': narration.get('variant_scripts', True) is True,
                          'rotate_voice': narration.get('rotate_voice', True) is True}
    delivery=narration.get('delivery','friendly')
    if delivery not in ('friendly','lively','calm'):raise ValueError('朗读节奏无效。')
    clean['narration']['delivery']=delivery
    hu_voice=narration.get('hu_voice',HU_VOICES[0])
    if hu_voice not in HU_VOICES:raise ValueError('匈牙利语音色无效。')
    clean['narration']['hu_voice']=hu_voice
    clean['narration']['hu_auto']=narration.get('hu_auto',True) is True
    if clean['mode']=='ai':clean['narration']['fit_duration']=True
    library=config.get('library_ids',ids+[clean[k] for k in ('voice_id','bgm_id','subtitle_id') if clean[k]])
    if not isinstance(library,list) or len(library)>1000 or any(not isinstance(i,str) or i not in known for i in library):
        raise ValueError('当前任务素材池包含不存在的素材。')
    clean['library_ids']=list(dict.fromkeys(library+ids+[clean[k] for k in ('voice_id','bgm_id','subtitle_id') if clean[k]]))
    # Per-output narration: each render may carry its own voice, script and word timing.
    # These fields are derived by the server, so a stale count simply drops them and the
    # next render regenerates one entry per output instead of refusing to save.
    scripts=config.get('variant_narration') or []
    if scripts and (not isinstance(scripts,list) or len(scripts)!=clean['count']):
        scripts=[]
    if scripts:
        for script in scripts:
            if not isinstance(script,str) or not script.strip() or len(script)>3000:
                raise ValueError('每条成片的旁白须为 1–3000 字文本。')
        clean['variant_narration']=[script.strip() for script in scripts]
    voice_ids=config.get('variant_voice_ids') or []
    if voice_ids and (not isinstance(voice_ids,list) or len(voice_ids)!=clean['count']):
        voice_ids=[]
    if voice_ids:
        if any(not isinstance(v,str) or len(v)>200 for v in voice_ids):
            raise ValueError('每条成片的音色格式无效。')
        clean['variant_voice_ids']=list(voice_ids)
    entries=config.get('variant_audio') or []
    if entries and (not isinstance(entries,list) or len(entries)!=clean['count']):
        entries=[]
    if entries:
        checked_entries=[]
        for entry in entries:
            if not isinstance(entry,dict):raise ValueError('每条成片的配音资产格式无效。')
            audio_id,subtitle_id=entry.get('audio'),entry.get('subtitle')
            if audio_id not in known or known[audio_id]['kind']!='audio' or subtitle_id not in known or known[subtitle_id]['kind']!='subtitle':
                raise ValueError('每条成片的配音或字幕文件不存在。')
            entry_text=entry.get('text','')
            if not isinstance(entry_text,str) or len(entry_text)>3000:raise ValueError('每条成片的台词格式无效。')
            checked_entries.append({'audio':audio_id,'subtitle':subtitle_id,'duration':number(entry,'duration',0,0,3600),
                                    'voice':str(entry.get('voice') or '')[:200],'text':entry_text.strip()})
        clean['variant_audio']=checked_entries
        clean['library_ids']=list(dict.fromkeys(clean['library_ids']+[e['audio'] for e in checked_entries]+[e['subtitle'] for e in checked_entries]))
    brief=config.get('ai_brief') or {}
    if not isinstance(brief,dict):raise ValueError('AI 产品资料格式无效。')
    clean['ai_brief']={}
    for key,limit in [('product_name',150),('facts',4000),('audience',500),('goal',500),('script_override',3000)]:
        value=brief.get(key,'')
        if not isinstance(value,str) or len(value)>limit:raise ValueError('产品资料过长或格式错误。')
        clean['ai_brief'][key]=value.strip()
    language=brief.get('script_language','en-US')
    if not isinstance(language,str) or language not in SCRIPT_LANGUAGES:raise ValueError('旁白台词语言无效。')
    clean['ai_brief']['script_language']=language
    if clean['mode']=='ai' and language=='hu-HU' and known.get(clean['bgm_id'],{}).get('generated'):
        # Keep the asset in the library; an old synthesized voice is not music.
        clean['bgm_id']=None
    if clean['mode']=='ai':
        # AI mode: the single output duration is authoritative and doubles as the
        # storyboard target, so the narration is always fitted to it (3-120s).
        clean['duration']=number(config,'duration',20,3,120)
        clean['ai_brief']['target_duration']=clean['duration']
    else:
        clean['ai_brief']['target_duration']=number(brief,'target_duration',clean['duration'],3,120)
    if clean['mode']=='ai' and clean['ai_brief']['script_override']:
        # A fixed pasted script is shared verbatim across the batch.
        clean['narration']['variant_scripts']=False
    clean['ai_plan']=None
    story=config.get('ai_plan')
    if story is not None and not isinstance(story,dict):raise ValueError('AI 分镜格式错误。')
    if story and story.get('input_key')==request_key(clean,assets):
        clean['ai_plan']=validate_story(story,clean,assets)
        if isinstance(story.get('provider'),dict):clean['ai_plan']['provider']={k:story['provider'][k] for k in ('model','usage') if k in story['provider']}
        if clean['mode']=='ai':
            for i,variant in enumerate(clean['ai_plan']['variants']):
                ai_shot_frames(variant['beats'],known,clean['fps'],round(clean['duration']*clean['fps']),i)
    clean['ai_variant_index']=number(config,'ai_variant_index',0,0,7,True)
    clean.update(validate_caption_config(config))
    if clean['mode']!='ai' and ids and not any(clean['roles'][i] == 'body' for i in ids):
        raise ValueError('至少需要一个「片中」素材。')
    return clean


def dimensions(config):
    a, b = SIZES[config['ratio']]
    short = config['resolution']
    scale = short / min(a, b)
    return round(a*scale/2)*2, round(b*scale/2)*2


def moving_segments(segments,selected,fps,ai=False):
    """Fit with real source frames, not slow motion, frozen tails or input looping."""
    result=[]
    choices=[s for s in segments if selected[s['asset_id']]['kind']=='video']
    for beat_index,segment in enumerate(segments):
        asset=selected[segment['asset_id']]
        frames=round(segment['duration']*fps)
        if asset['kind']=='image':
            result.append({**segment,'frame_count':frames,'beat_index':beat_index});continue
        remaining=frames;chunk=0
        while remaining:
            candidate=segment if chunk==0 or not choices else choices[(beat_index+chunk)%len(choices)]
            asset=selected[candidate['asset_id']]
            speed=1.0 if ai else segment['speed']
            duration=asset.get('video_duration') or asset.get('duration',0)
            # Leave a frame of decoding margin at EOF, including VFR/container rounding.
            capacity=math.floor(max(0,duration-1/fps)/speed*fps+1e-6)
            if capacity<1:raise ValueError('某段视频没有足够的可用画面，请移除该素材。')
            count=min(remaining,capacity);length=count/fps
            start=min(max(0,candidate['start']),max(0,duration-length*speed-1/fps))
            result.append({**segment,'asset_id':asset['id'],'name':asset['name'],'start':start,
                           'source_end':start+length*speed,'duration':length,'frame_count':count,'speed':speed,
                           'beat_index':beat_index,'continuation':chunk>0,
                           'requested_asset_id':segment['asset_id'],'requested_source_start':segment['start'],
                           'requested_source_end':segment.get('source_end'),
                           'timing_policy':'real-frames-hard-cut'})
            remaining-=count;chunk+=1
            if len(result)>2000:raise ValueError('源片段太短，镜头数量过多，请加入更长的视频素材。')
    return result


def ai_shot_frames(beats,assets,fps,total_frames,variant):
    """Frame-exact locked lengths and proportional, bounded automatic lengths."""
    import heapq

    frames=[0]*len(beats)
    capacities={}
    for i,beat in enumerate(beats):
        asset=assets[beat['asset_id']]
        duration=asset.get('video_duration') or asset.get('duration') or 0
        image=asset['kind']=='image'
        explicit=beat.get('shot_duration')
        if explicit is None:
            capacities[i]=total_frames if image else math.floor(max(0,duration*fps-1)+1e-6)
            if capacities[i]<1:
                raise ValueError(f'第 {variant+1} 条第 {i+1} 个镜头的素材没有足够的可用画面。')
        else:
            frames[i]=round(explicit*fps)
            available=math.floor(max(0,(duration-beat['source_start'])*fps-1)+1e-6)
            if not image and frames[i]>available:
                raise ValueError(f'第 {variant+1} 条第 {i+1} 个镜头从当前源起点最多可播放 {available/fps:.2f} 秒，请缩短时长或提前源起点。')
    remaining=total_frames-sum(frames)
    if remaining<len(capacities) or (not capacities and remaining):
        raise ValueError(f'第 {variant+1} 条手动镜头时长与成片总时长不匹配，请调整或留空部分镜头，让系统自动分配。')
    if not capacities:return frames
    # If the available footage cannot fill the requested duration in one shot
    # per beat, let moving_segments add real hard cuts to automatic slots only.
    weights={i:max(.25,beats[i]['source_end']-beats[i]['source_start']) for i in capacities}
    if sum(capacities.values())<remaining:
        limits={i:remaining for i in capacities}
    else:
        limits=capacities
    queue=[]
    minimum=min(fps,remaining//len(limits))
    for i,limit in limits.items():
        frames[i]=min(capacities[i],minimum)
        if frames[i]<limit:
            heapq.heappush(queue,((frames[i]+1)/weights[i],i))
    for _ in range(remaining-sum(frames[i] for i in limits)):
        _,i=heapq.heappop(queue)
        frames[i]+=1
        if frames[i]<limits[i]:
            heapq.heappush(queue,((frames[i]+1)/weights[i],i))
    return frames


def make_plan(config, assets, variant):
    """Reserve head/tail slots; fill body exactly, compensating transition overlap."""
    by_id = {a['id']: a for a in assets}
    selected = {identity: by_id[identity] for identity in config['asset_ids']}
    if not selected:
        raise ValueError('请先选择至少一个视频或图片素材。')
    if config['mode']=='ai':
        story=config.get('ai_plan')
        if not story:raise ValueError('请先生成 AI 分镜，或直接开始让 AI 自动分析。')
        index=variant
        if not 0<=index<len(story['variants']):raise ValueError('AI 分镜编号无效。')
        beats=story['variants'][index]['beats'];fps=config['fps'];total_frames=round(config['duration']*fps)
        target=total_frames/fps
        frames=ai_shot_frames(beats,selected,fps,total_frames,index)
        segments=[]
        for beat,count in zip(beats,frames):
            asset=selected[beat['asset_id']]
            length=count/fps
            locked=beat.get('shot_duration') is not None
            segments.append({'asset_id':asset['id'],'name':asset['name'],'role':'head' if beat['stage']=='hook' else 'tail' if beat['stage']=='cta' else 'body',
                             'stage':beat['stage'],'reason':beat['reason'],'narration':beat['narration'],
                             'start':beat['source_start'],'source_end':beat['source_start']+length if locked else beat['source_end'],
                             'duration':length,'speed':1,'length_locked':locked})
        segments=moving_segments(segments,selected,fps,ai=True)
        return {'variant':index+1,'duration':target,'overlap':0,'transition':'none','timing_policy':'real-frames-hard-cut','segments':segments,'width':dimensions(config)[0],
                'height':dimensions(config)[1],'fps':fps,'strategy':'ai-storyboard','angle':story['variants'][index]['angle']}
    groups = {role: [a for a in selected.values() if config['roles'].get(a['id'], 'body') == role]
              for role in ('head', 'body', 'tail')}
    if not groups['body']:
        raise ValueError('至少需要一个片中素材。')
    rng = random.Random(config['seed'] + variant * 100003)
    fps = config['fps']
    target = round(config['duration']*fps)/fps
    overlap = 0
    nominal = max(config['clip_duration'], overlap*2 + .25)
    plan = []
    covered = 0
    previous = None
    cursor = variant

    def add(role, length):
        nonlocal covered, previous, cursor
        pool = groups[role]
        if config['mode'] == 'random':
            candidates = [a for a in pool if a['id'] != previous] or pool
            asset = rng.choice(candidates)
        else:
            asset = pool[cursor % len(pool)]
            cursor += 1
        length = round(length*fps)/fps
        source_length = length * config['speed']
        duration = asset.get('duration', 0)
        start = rng.uniform(0, max(0, duration-source_length)) if config['mode'] == 'random' and asset['kind'] == 'video' else 0
        item = {'asset_id': asset['id'], 'name': asset['name'], 'role': role,
                'start': round(start, 4), 'duration': length, 'speed': config['speed']}
        plan.append(item)
        covered += length - (overlap if len(plan) > 1 else 0)
        previous = asset['id']

    reserved = min(nominal, target/4) if groups['tail'] else 0
    if groups['head']:
        add('head', min(nominal, target/4))
    while covered < target-reserved-1/fps:
        needed = target-reserved-covered + (overlap if plan else 0)
        # Tail contributes its own overlap; compensate in the final body.
        if reserved:
            needed += overlap
        if needed <= nominal + .6:
            add('body', needed)
            break
        add('body', nominal)
    if reserved:
        add('tail', target-covered+overlap)
    # Last-frame rounding stays within a frame of the requested output duration.
    plan=moving_segments(plan,selected,fps)
    return {'variant': variant+1, 'duration': target, 'overlap': 0,'transition':'none','timing_policy':'real-frames-hard-cut', 'segments': plan,
            'width': dimensions(config)[0], 'height': dimensions(config)[1], 'fps': fps}


class Renderer:
    def __init__(self, stop: threading.Event, progress):
        self.stop = stop
        self.progress = progress

    def run(self, args, cwd, duration, report):
        if self.stop.is_set():
            raise Cancelled()
        log = Path(cwd)/'ffmpeg.log'
        with log.open('ab') as error:
            process = subprocess.Popen([binary('ffmpeg'), '-hide_banner', '-loglevel', 'error',
                                        '-y', '-nostdin', '-progress', 'pipe:1', '-nostats',
                                        '-filter_complex_threads', '1', *args], cwd=cwd,
                                       stdout=subprocess.PIPE, stderr=error, creationflags=CREATE_FLAGS)
            def watcher():
                while process.poll() is None:
                    if self.stop.wait(.15):
                        try:
                            process.kill()
                        except OSError:
                            pass
                        return
            monitor = threading.Thread(target=watcher, daemon=True)
            monitor.start()
            assert process.stdout
            try:
                for raw in process.stdout:
                    line = raw.decode('utf-8', 'replace').strip()
                    if line.startswith('out_time_us='):
                        try:
                            report(min(.99, int(line.partition('=')[2])/1000000/max(.01, duration)))
                        except ValueError:
                            pass
                code = process.wait()
            finally:
                process.stdout.close()
                if process.poll() is None:
                    process.kill()
                    process.wait()
                monitor.join(timeout=.3)
        if self.stop.is_set():
            raise Cancelled()
        if code:
            detail = log.read_bytes()[-2400:].decode('utf-8', 'replace')
            raise ValueError('FFmpeg 渲染失败：' + detail)
        report(1)

    def render(self, config, assets, variant, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        success = False
        try:
            result = self._render(config, assets, variant, directory)
            success = True
            return result
        finally:
            for item in directory.iterdir():
                if item.name.startswith(('clip-', 'joined-')) or item.name in ('assembled.mp4', 'concat.txt', 'font.ttf'):
                    item.unlink(missing_ok=True)
            if not success:
                (directory/'video.mp4').unlink(missing_ok=True)

    def _render(self, config, assets, variant, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        by_id = {a['id']: a for a in assets}
        # Older uploads only recorded container duration, which can outlast the video stream.
        for identity in config['asset_ids']:
            if by_id[identity]['kind']=='video':by_id[identity]={**by_id[identity],**probe(by_id[identity]['path'])}
        assets=list(by_id.values())
        plan = make_plan(config, assets, variant)
        (directory/'timeline.json').write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding='utf-8')
        width, height, fps = plan['width'], plan['height'], plan['fps']
        total_steps = len(plan['segments']) + 2
        normalized = []
        for index, segment in enumerate(plan['segments']):
            asset = by_id[segment['asset_id']]
            output = directory/f'clip-{index:04d}.mp4'
            length, speed = segment['duration'], segment['speed']
            args = []
            if asset['kind'] == 'image':
                args += ['-loop', '1', '-framerate', str(fps), '-i', asset['path']]
            else:
                args += ['-ss',f'{segment["start"]:.9f}','-t',f'{segment["source_end"]-segment["start"]:.9f}','-i',asset['path']]
            has_audio = asset.get('has_audio', False) and asset['kind'] == 'video'
            if not has_audio:
                args += ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo']
            if config['fit'] == 'crop':
                scale = f'scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}'
            else:
                scale = f'scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black'
            filters = f'setpts=(PTS-STARTPTS)/{speed},{scale},setsar=1,fps={fps},format=yuv420p'
            audio_filter = f'atempo={speed},aresample=48000,aformat=channel_layouts=stereo,apad' if has_audio else 'anull'
            args += ['-map', '0:v:0', '-map', '0:a:0' if has_audio else '1:a:0',
                     '-vf', filters, '-af', audio_filter, '-t', str(length),
                     '-frames:v',str(segment['frame_count']),
                     '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-threads', '2',
                     '-video_track_timescale', '90000', '-c:a', 'aac', '-ar', '48000', '-ac', '2',
                     '-b:a', '128k', '-movflags', '+faststart', str(output)]
            self.run(args, directory, length,
                     lambda p, i=index: self.progress((i+p)/total_steps, f'处理镜头 {i+1}/{len(plan["segments"])}'))
            if probe(output)['video_frames']!=segment['frame_count']:
                raise ValueError('源视频可解码画面不足；已停止生成，不会用停格帧补齐。请换用更长的源片段。')
            normalized.append(output)
        merged = directory/'assembled.mp4'
        concat = directory/'concat.txt'
        concat.write_text('\n'.join(f"file '{p.name}'" for p in normalized), encoding='utf-8')
        # Re-clock by decoded frame count: AAC packet padding must not hold a video frame at cuts.
        args = ['-reinit_filter','0','-f','concat','-safe','0','-i',str(concat),'-map','0:v','-map','0:a',
                '-vf',f'settb=expr=1/{fps},setpts=N','-fps_mode','passthrough','-frames:v',str(round(plan['duration']*fps)),
                '-af',f'atrim=duration={plan["duration"]},asetpts=PTS-STARTPTS',
                '-c:v','libx264','-preset','veryfast','-crf','20','-threads','2','-c:a','aac',
                '-movflags','+faststart',str(merged)]
        if args:
            self.run(args, directory, plan['duration'],
                     lambda p: self.progress((len(normalized)+p)/total_steps, '拼接视频'))
        output = directory/'video.mp4'
        args = ['-reinit_filter','0','-i', str(merged)]
        audio_inputs = []
        input_index = 1
        for field, volume, loop in [('bgm_id', 'bgm_volume', True), ('voice_id', 'voice_volume', False)]:
            if config[field]:
                if loop:
                    args += ['-stream_loop', '-1']
                args += ['-i', by_id[config[field]]['path']]
                audio_inputs.append((input_index, config[volume], field))
                input_index += 1
        graph = [f'[0:a]volume={config["source_volume"]},apad[base]']
        labels = ['[base]']
        for i, volume, field in audio_inputs:
            conditioning='aresample=48000,aformat=channel_layouts=stereo,'
            if field=='voice_id' and config['mode']=='ai' and config.get('ai_brief',{}).get('script_language')=='hu-HU':
                # Level the actual narration before the user volume slider, not the entire mix.
                conditioning=(f'aformat=channel_layouts=stereo,atrim=duration={plan["duration"]:.6f},'
                              'loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,')
            graph.append(f'[{i}:a]{conditioning}volume={volume},apad[a{i}]')
            labels.append(f'[a{i}]')
        graph.append(''.join(labels) + f'amix=inputs={len(labels)}:duration=first:normalize=0,'
                     f'alimiter=limit=0.95:level=0[audio]')
        vf = []
        caption_track = None
        if config['subtitle_id']:
            caption_text = validate_srt(by_id[config['subtitle_id']]['path'])
            (directory/'captions.srt').write_text(caption_text, encoding='utf-8')
            generated=by_id[config['subtitle_id']].get('generated',{})
            caption_track = create_track(caption_text, {**config,'emoji_mode':'off'}, directory, width, height, plan['duration'],
                                         word_timings=generated.get('words'),timing_method=generated.get('timing_method','estimated-word-duration'),
                                         run_ffmpeg=self.run)
            vf.append(caption_track['filter'])
        if config['title'].strip():
            (directory/'title.txt').write_text(config['title'], encoding='utf-8')
            candidates = [Path(os.environ.get('WINDIR', 'C:/Windows'))/'Fonts'/'msyh.ttc',
                          Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')]
            font = next((p for p in candidates if p.is_file()), None)
            if font:
                shutil.copyfile(font, directory/'font.ttf')
                vf.append(f"drawtext=fontfile='font.ttf':textfile='title.txt':expansion=none:fontcolor=white:fontsize={max(18, width//24)}:"
                          f"box=1:boxcolor=black@0.5:boxborderw=12:x=(w-text_w)/2:y=h*0.08")
            else:
                raise ValueError('未找到标题字体，请安装字体或清空标题。')
        graph.append(f'[0:v]settb=expr=1/{fps},setpts=N,' + (','.join(vf) if vf else 'null') + '[captionbase]')
        if caption_track:
            image_inputs, caption_graph = emoji_filters(caption_track, input_index)
            for image in image_inputs:
                args += ['-loop', '1', '-framerate', str(fps), '-i', image]
            graph.extend(caption_graph)
        else:
            graph.append('[captionbase]format=yuv420p[video]')
        graph_path = directory/'final-graph.txt'
        graph_path.write_text(';'.join(graph), encoding='utf-8')
        args += ['-filter_complex_script', str(graph_path), '-map', '[video]', '-map', '[audio]',
                 '-t', str(plan['duration']),'-frames:v',str(round(plan['duration']*fps)),'-fps_mode','passthrough', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
                 '-threads', '2', '-c:a', 'aac', '-b:a', '192k', '-ar', '48000', '-ac', '2',
                 '-movflags', '+faststart', str(output)]
        if caption_track and caption_track['groups']:
            args[-1:-1] = ['-metadata', 'comment=Emoji graphics: Twemoji by Twitter, Inc. and contributors; CC BY 4.0; https://github.com/twitter/twemoji']
        self.run(args, directory, plan['duration'],
                 lambda p: self.progress((len(normalized)+1+p)/total_steps, '混音与字幕'))
        info = probe(output)
        if abs(info['duration']-plan['duration']) > .25 or info['width'] != width or info['height'] != height or info['video_frames']!=round(plan['duration']*fps):
            (directory/'validation-error.json').write_text(json.dumps({'actual':info,'expected_duration':plan['duration'],'expected_frames':round(plan['duration']*fps)},ensure_ascii=False,indent=2),encoding='utf-8')
            raise ValueError('成片校验失败：时长或分辨率不符合任务设置。')
        if self.stop.is_set():
            raise Cancelled()
        thumb = directory/'cover.jpg'
        subprocess.run([binary('ffmpeg'), '-hide_banner', '-loglevel', 'error', '-y', '-i', str(output),
                        '-frames:v', '1', '-vf', 'scale=320:-2', str(thumb)],
                       capture_output=True, timeout=60, creationflags=CREATE_FLAGS)
        for item in directory.iterdir():
            if item.name.startswith(('clip-', 'joined-')) or item.name in ('assembled.mp4', 'concat.txt', 'font.ttf'):
                item.unlink(missing_ok=True)
        return {'filename': str(output), 'cover': str(thumb) if thumb.exists() else None,
                'timeline': str(directory/'timeline.json'), 'bytes': output.stat().st_size, **info}
