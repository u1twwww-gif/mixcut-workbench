"""Local-only batch mixing app, using Python 3.10+ standard library and FFmpeg."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mimetypes
import math
import os
import queue
import random
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
import webbrowser
import zipfile
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from engine import AUDIO_EXT, IMAGE_EXT, VIDEO_EXT, HU_VOICES, Cancelled, Renderer, binary, make_plan, probe, validate_config, validate_srt
from speech import CASEY_VOICE, DEFAULT_ENGLISH_VOICE, ENGLISH_WORKBENCH_VOICES, FIXED_ENGLISH_VOICES, synthesize, voices, speech_key
from captions import CATALOG, STYLES, STYLE_IDS, inspect_cues
from ai_director import MAX_ASSETS, Settings, analyze, request_key, validate_story, completion,vision_probe

ROOT = Path(__file__).resolve().parent
ACTIVE = {'queued', 'rendering'}


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


class App:
    def __init__(self, data_dir, session_token=None):
        self.root = Path(data_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.instance_lock = (self.root/'.instance.lock').open('a+b')
        self.instance_lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.instance_lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.instance_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.instance_lock.close()
            raise ValueError('此数据目录已有混剪服务在运行。')
        (self.root/'uploads').mkdir(exist_ok=True)
        (self.root/'renders').mkdir(exist_ok=True)
        self.db_path = self.root/'library.sqlite3'
        self.lock = threading.RLock()
        self.speech_lock = threading.Lock()
        self.thumbnail_lock=threading.Lock()
        self.ai_settings=Settings(self.root)
        (self.root/'thumbnails').mkdir(exist_ok=True)
        self.pending = queue.Queue()
        self.stops = {}
        self.shutting_down = threading.Event()
        self.token = session_token or secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS assets (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        for job in self.jobs():
            if job['status'] in ACTIVE:
                self.update(job['id'], status='failed', message='服务已重启，点击重新生成可继续。')
            if job.get('experience_version')!='1.4':
                config=job['config']
                config.update(emoji_mode='off',emoji_overrides={},subtitle_style='progressive',subtitle_size=max(26,config.get('subtitle_size',20)))
                voice=config.get('narration',{}).get('voice','')
                english=bool(re.search('[A-Za-z]',config.get('narration',{}).get('text',''))) and not re.search('[\u4e00-\u9fff]',config.get('narration',{}).get('text',''))
                if voice in ('','Microsoft Zira Desktop') or (voice=='Microsoft Huihui Desktop' and english):
                    config.setdefault('narration',{})['voice']='edge:en-US-AvaMultilingualNeural'
                elif voice=='piper:en_US-joe-medium':
                    config['narration']['voice']='edge:en-US-AndrewMultilingualNeural'
                self.update(job['id'],config=config,experience_version='1.4')
        self.worker = threading.Thread(target=self.work, daemon=True)
        self.worker.start()

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.db_path, timeout=30)
        try:
            connection.execute('PRAGMA journal_mode=WAL')
            with connection:
                yield connection
        finally:
            connection.close()

    def records(self, table):
        with self.db() as db:
            return [self.paths(table, json.loads(row[0]), stored=False) for row in db.execute(f'SELECT payload FROM {table} ORDER BY rowid DESC')]

    def paths(self, table, item, stored):
        # Store relative paths so the application and its data folder can move together.
        item = json.loads(json.dumps(item, ensure_ascii=False))
        entries = [(item, 'path')] if table == 'assets' else [(result, field) for result in item.get('results', [])
                                                            for field in ('filename', 'cover', 'timeline')]
        for entry, field in entries:
            value = entry.get(field)
            if not value:
                continue
            path = Path(value)
            if stored and path.is_absolute() and path.is_relative_to(self.root):
                entry[field] = path.relative_to(self.root).as_posix()
            elif not stored and not path.is_absolute():
                entry[field] = str(self.root/path)
        return item

    def assets(self):
        return self.records('assets')

    def jobs(self):
        return self.records('jobs')

    def get(self, table, identity):
        with self.db() as db:
            row = db.execute(f'SELECT payload FROM {table} WHERE id=?', (identity,)).fetchone()
        if not row:
            raise ValueError('记录不存在。')
        return self.paths(table, json.loads(row[0]), stored=False)

    def save(self, table, item):
        with self.db() as db:
            db.execute(f'INSERT OR REPLACE INTO {table}(id,payload) VALUES (?,?)',
                       (item['id'], json.dumps(self.paths(table, item, stored=True), ensure_ascii=False)))
        return item

    def update(self, identity, **changes):
        with self.lock:
            job = self.get('jobs', identity)
            job.update(changes)
            job['updated_at'] = now()
            return self.save('jobs', job)

    def public_asset(self, asset):
        return {k: v for k, v in asset.items() if k != 'path'} | {'url': f'/api/assets/{asset["id"]}/file'}

    def public_job(self, job):
        result = dict(job)
        result['results'] = [{k: v for k, v in item.items() if k not in ('filename', 'cover', 'timeline')}
                             | {'url': f'/api/jobs/{job["id"]}/results/{index}/video',
                                'cover_url': f'/api/jobs/{job["id"]}/results/{index}/cover' if item.get('cover') else None,
                                'timeline_url': f'/api/jobs/{job["id"]}/results/{index}/timeline'}
                             for index, item in enumerate(job['results'])]
        return result

    def create_job(self, payload):
        config = validate_config(payload.get('config', {}), self.assets())
        title = str(payload.get('name', '')).strip()[:100] or '未命名混剪任务'
        job = {'id': uuid.uuid4().hex, 'name': title, 'config': config, 'status': 'draft',
               'experience_version':'1.4',
               'progress': 0, 'message': '等待添加素材与生成', 'results': [],
               'created_at': now(), 'updated_at': now()}
        return self.save('jobs', job)

    def create_speech(self, payload, stop=None):
        acquired = self.speech_lock.acquire(blocking=False)
        while not acquired and stop is not None:
            if stop.is_set():
                raise Cancelled()
            acquired = self.speech_lock.acquire(timeout=.15)
        if not acquired:
            raise ValueError('已有配音正在生成，请稍后重试。')
        audio_id, subtitle_id = uuid.uuid4().hex, uuid.uuid4().hex
        audio = self.root/'uploads'/(audio_id+'.wav')
        subtitle = self.root/'uploads'/(subtitle_id+'.srt')
        try:
            if stop is not None and stop.is_set():
                raise Cancelled()
            metadata = synthesize(payload.get('text'), payload.get('voice'), payload.get('rate', 0), audio, subtitle, stop=stop,delivery=payload.get('delivery','friendly'))
            info = probe(audio)
            validate_srt(subtitle)
            stamp = now()
            stem = '文案配音 '+datetime.now().strftime('%m%d-%H%M%S')
            audio_asset = {'id': audio_id, 'name': stem+'.wav', 'kind': 'audio', 'path': str(audio),
                           'bytes': audio.stat().st_size, 'sha256': hashlib.sha256(audio.read_bytes()).hexdigest(),
                           'created_at': stamp, 'generated': metadata, **info}
            subtitle_asset = {'id': subtitle_id, 'name': stem+'.srt', 'kind': 'subtitle', 'path': str(subtitle),
                              'bytes': subtitle.stat().st_size, 'sha256': hashlib.sha256(subtitle.read_bytes()).hexdigest(),
                              'created_at': stamp, 'duration': metadata['duration'], 'width': 0, 'height': 0,
                              'has_audio': False, 'has_video': False, 'generated': metadata}
            if payload.get('task_id'):
                self.get('jobs',payload['task_id'])
                audio_asset['task_id']=subtitle_asset['task_id']=payload['task_id']
            with self.lock:
                if stop is not None and stop.is_set():
                    raise Cancelled()
                with self.db() as db:
                    for asset in (audio_asset, subtitle_asset):
                        db.execute('INSERT INTO assets(id,payload) VALUES (?,?)',
                                   (asset['id'], json.dumps(self.paths('assets', asset, stored=True), ensure_ascii=False)))
            return {'audio': self.public_asset(audio_asset), 'subtitle': self.public_asset(subtitle_asset), **metadata}
        except Exception:
            audio.unlink(missing_ok=True)
            subtitle.unlink(missing_ok=True)
            raise
        finally:
            self.speech_lock.release()

    def fit_ai_narration(self,identity,response,target,stop):
        # AI mode pins the output length: short narration is padded, long narration is
        # sped up and trimmed, so the measured voice never overrides the requested duration.
        if abs(response['duration']-target)<=.15:return response
        audio=self.get('assets',response['audio']['id']);sub=self.get('assets',response['subtitle']['id'])
        version='fit-hu-conversational-v1' if audio.get('generated',{}).get('delivery_profile')=='hu-conversational-v1' else 'fit-target-v1'
        fingerprint=hashlib.sha256(f'{version}:{audio["sha256"]}:{target:.3f}'.encode()).hexdigest()
        cached=[a for a in self.assets() if a.get('generated',{}).get('fingerprint')==fingerprint and Path(a['path']).is_file()]
        found_audio=next((a for a in cached if a['kind']=='audio'),None);found_sub=next((a for a in cached if a['kind']=='subtitle'),None)
        if found_audio and found_sub:return {'audio':self.public_asset(found_audio),'subtitle':self.public_asset(found_sub),**found_audio['generated']}
        from narration_fit import retime
        audio_id,sub_id=uuid.uuid4().hex,uuid.uuid4().hex
        output=self.root/'uploads'/(audio_id+'.wav');subtitle=self.root/'uploads'/(sub_id+'.srt')
        try:
            metadata=retime(audio['path'],sub['path'],output,subtitle,target,audio['generated'],stop)
            metadata['fingerprint']=fingerprint
            items=[]
            for identity_,kind,path in ((audio_id,'audio',output),(sub_id,'subtitle',subtitle)):
                info=probe(path) if kind=='audio' else {'duration':metadata['duration'],'width':0,'height':0,'has_audio':False,'has_video':False}
                items.append({'id':identity_,'kind':kind,'path':str(path),'name':'对齐目标时长 '+path.suffix,'bytes':path.stat().st_size,
                              'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'created_at':now(),'task_id':identity,'generated':metadata,**info})
            validate_srt(subtitle)
            with self.lock:
                if stop.is_set():raise Cancelled()
                with self.db() as db:
                    for item in items:db.execute('INSERT INTO assets(id,payload) VALUES (?,?)',(item['id'],json.dumps(self.paths('assets',item,stored=True),ensure_ascii=False)))
            return {'audio':self.public_asset(items[0]),'subtitle':self.public_asset(items[1]),**metadata}
        except Exception:
            output.unlink(missing_ok=True);subtitle.unlink(missing_ok=True);raise

    def variant_scripts(self, config):
        """One script per output: AI writes fresh lines per variant, manual mode splits paragraphs."""
        narration = config.get('narration') or {}
        count = config['count']
        if config['mode'] == 'ai':
            plan = config.get('ai_plan') or {}
            variants = plan.get('variants') or []
            if narration.get('variant_scripts', True):
                texts = [str(v.get('narration') or '').strip() for v in variants]
            else:
                texts = [str(plan.get('narration') or '').strip()] * len(variants)
            texts = [t for t in texts if t]
            if not texts:
                return []
            while len(texts) < count:
                texts.append(texts[len(texts) % len(texts)])
            return texts[:count]
        text = str(narration.get('text') or '').strip()
        if not text:
            return []
        if narration.get('variant_scripts', True):
            blocks = [block.strip() for block in re.split(r'\n\s*\n', text) if block.strip()]
            if len(blocks) >= count:
                return blocks[:count]
            if len(blocks) > 1:
                return [blocks[index % len(blocks)] for index in range(count)]
        return [text] * count

    def variant_voices(self, config):
        """Pick one voice per output; rotation uses each available voice before repeating.

        Once a batch has voices assigned the same list is reused, so re-rendering a task
        hits the speech cache instead of synthesizing a new random set every run.
        """
        narration = config.get('narration') or {}
        count = config['count']
        if config['mode']=='ai' and config.get('ai_brief',{}).get('script_language')=='hu-HU':
            return [narration.get('hu_voice',HU_VOICES[0])] * count
        selected = narration.get('voice')
        if selected not in FIXED_ENGLISH_VOICES:selected=DEFAULT_ENGLISH_VOICE
        if count <= 1 or not narration.get('rotate_voice', True):
            return [selected] * count
        if selected==CASEY_VOICE:selected=DEFAULT_ENGLISH_VOICE
        existing = [voice for voice in (config.get('variant_voice_ids') or [])
                    if voice in ENGLISH_WORKBENCH_VOICES]
        if len(existing) >= count:
            return existing[:count]
        try:
            pool = [voice['id'] for voice in voices().get('voices', []) if voice.get('id') in ENGLISH_WORKBENCH_VOICES]
        except Exception:
            pool = []
        if not pool:
            return (existing + [selected] * count)[:count]
        remaining = [voice for voice in pool if voice not in existing] or pool[:]
        random.shuffle(remaining)
        chosen = existing[:]
        while len(chosen) < count:
            for voice in remaining:
                if len(chosen) >= count:
                    break
                chosen.append(voice)
            random.shuffle(remaining)
        return chosen[:count]

    def prepare_narration(self, identity, run_id, config, stop, persist=True):
        hungarian=config['mode']=='ai' and config['ai_brief'].get('script_language')=='hu-HU'
        if hungarian:
            # Keep explicitly imported speech, but never reuse a previous language's mix.
            assets={a['id']:a for a in self.assets()}
            clean={k:v for k,v in config.items()
                   if k not in ('variant_audio','ai_scene_times','variant_scene_times')}
            clean['variant_narration']=self.variant_scripts(config)
            for field in ('voice_id','subtitle_id'):
                if assets.get(clean[field],{}).get('generated'):
                    clean[field]=None
            if not clean['narration'].get('hu_auto',True) or clean['voice_id']:
                return clean
            config=clean
        narration = config.get('narration', {})
        base = str(narration.get('text', '') or '').strip()
        scripts = self.variant_scripts(config)
        if not scripts and not base:
            return config
        count = config['count']
        voices_per_output = self.variant_voices(config)
        self.update_run(identity, run_id, progress=1,
                        message='正在生成每条的独立旁白与字幕…' if count > 1 else '正在生成旁白音频与同步字幕…')
        entries = []
        notice = ''
        for index in range(count):
            if stop.is_set():
                raise Cancelled()
            text = scripts[index] if index < len(scripts) else base
            voice = voices_per_output[index] if index < len(voices_per_output) else narration.get('voice')
            label='Casey · 本机生成，可能需数分钟' if voice==CASEY_VOICE else (voice or '默认音色')
            self.update_run(identity, run_id, message=f'正在生成第 {index+1}/{count} 条旁白（{label}）…')
            fingerprint = speech_key(text, voice, narration.get('rate', 0), narration.get('delivery', 'friendly'))
            cached = [a for a in self.assets() if a.get('generated', {}).get('fingerprint') == fingerprint
                      and Path(a['path']).is_file()]
            audio = next((a for a in cached if a['kind'] == 'audio'), None)
            subtitle = next((a for a in cached if a['kind'] == 'subtitle'), None)
            if audio and subtitle:
                response = {'audio': audio, 'subtitle': subtitle, **audio['generated']}
            else:
                try:
                    response = self.create_speech({**narration, 'text': text, 'voice': voice, 'task_id': identity}, stop=stop)
                except ValueError as error:
                    if hungarian:raise ValueError('匈牙利语联网配音失败。请检查联网后重试，或导入匈牙利语音频。未改用英语。') from error
                    raise
            if hungarian and response.get('voice')!=voice:
                raise ValueError('返回的音色与匈牙利语设置不匹配，已停止导出。')
            if config['mode'] == 'ai':
                response = self.fit_ai_narration(identity, response, min(120, max(3, config['duration'])), stop)
            notice = response.get('voice_notice', '') or notice
            entries.append({'audio': response['audio']['id'], 'subtitle': response['subtitle']['id'],
                            'duration': float(response.get('duration') or 0),
                            'voice': response.get('voice') or voice or '', 'text': text})
        with self.lock:
            if stop.is_set():
                raise Cancelled()
            config = json.loads(json.dumps(config))
            first = entries[0]
            config['voice_id'] = first['audio']
            if not hungarian:config['narration']['voice'] = first['voice']
            config['variant_audio'] = entries
            config['variant_narration'] = [entry['text'] for entry in entries]
            config['variant_voice_ids'] = [entry['voice'] for entry in entries]
            config['library_ids'] = list(dict.fromkeys(config.get('library_ids', [])
                                                       + [entry['audio'] for entry in entries] + [entry['subtitle'] for entry in entries]))
            if narration.get('apply_subtitle', True):
                if config.get('subtitle_id') != first['subtitle']:
                    config['emoji_overrides'] = {}
                config['subtitle_id'] = first['subtitle']
            if narration.get('fit_duration', True) and config['mode'] != 'ai':
                # AI mode keeps the user's duration; every voice was fitted to it above.
                longest = max(entry['duration'] for entry in entries)
                config['duration'] = max(3, math.ceil((longest + .15) * 10) / 10)
            config = validate_config(config, self.assets())
            changes = {'config': config} if persist else {}
            label = '每条旁白已就绪' if count > 1 else '旁白已就绪'
            self.update_run(identity, run_id, **changes, message=f'{label}，正在合入视频。' + notice)
        return config

    def attach_assets(self,identity,ids):
        with self.lock:
            job=self.get('jobs',identity)
            if job['status'] in ACTIVE:raise ValueError('生成期间不能修改任务素材。')
            config=job['config'];known={a['id']:a for a in self.assets()}
            if not isinstance(ids,list) or any(i not in known for i in ids):raise ValueError('待加入素材不存在。')
            config['library_ids']=list(dict.fromkeys(config.get('library_ids',config['asset_ids'])+ids))
            for i in ids:
                if known[i]['kind'] in ('video','image') and i not in config['asset_ids']:
                    config['asset_ids'].append(i);config['roles'][i]='body'
            if any(known[i]['kind'] in ('video','image') for i in ids):config['ai_plan']=None
            return self.update(identity,config=validate_config(config,self.assets()))

    def thumbnail(self,identity):
        asset=self.get('assets',identity)
        if asset['kind'] not in ('video','image'):raise ValueError('该素材没有画面。')
        output=self.root/'thumbnails'/(identity+'.jpg')
        with self.thumbnail_lock:
            if not output.exists():
                command=[binary('ffmpeg'),'-v','error','-y']
                if asset['kind']=='video':command+=['-ss',str(min(.5,asset['duration']*.1))]
                command+=['-i',asset['path'],'-frames:v','1','-vf','scale=320:240:force_original_aspect_ratio=decrease,pad=320:240:(ow-iw)/2:(oh-ih)/2','-q:v','5',str(output)]
                result=__import__('subprocess').run(command,capture_output=True,timeout=30,creationflags=__import__('engine').CREATE_FLAGS)
                if result.returncode:output.unlink(missing_ok=True);raise ValueError('素材封面提取失败。')
        return output

    def start(self, identity, analysis_only=False):
        with self.lock:
            job = self.get('jobs', identity)
            if job['status'] in ACTIVE:
                raise ValueError('该任务已在队列中。')
            if not job['config']['asset_ids']:
                raise ValueError('请先选择视频或图片素材。')
            binary('ffmpeg')
            binary('ffprobe')
            config = validate_config(job['config'], self.assets())
            if analysis_only:config['mode']='ai'
            if config['mode']=='ai':
                self.ai_settings.connection()
                if len(config['asset_ids'])>MAX_ASSETS or config['count']>8:raise ValueError(f'AI 模式每批支持最多 {MAX_ASSETS} 个素材、8 条成片。')
            # Ensure inputs still exist before accepting a render job.
            for asset in self.assets():
                if asset['id'] in config['asset_ids'] or asset['id'] in (config['bgm_id'], config['voice_id'], config['subtitle_id']):
                    if not Path(asset['path']).is_file():
                        raise ValueError('素材文件已被移动，请重新导入。')
            stop = threading.Event()
            run_id = uuid.uuid4().hex
            self.stops[identity] = stop
            job = self.update(identity, status='queued', progress=0, results=job['results'] if analysis_only else [], message='排队等待 AI 分析' if analysis_only else '排队等待渲染', config=config, run_id=run_id,analysis_only=analysis_only)
            self.pending.put((identity, stop, run_id))
            return job

    def update_run(self, identity, run_id, **changes):
        with self.lock:
            job = self.get('jobs', identity)
            if job.get('run_id') != run_id:
                raise Cancelled()
            return self.update(identity, **changes)

    def cancel(self, identity):
        with self.lock:
            job = self.get('jobs', identity)
            if job['status'] not in ACTIVE:
                raise ValueError('该任务当前没有运行。')
            self.stops[identity].set()
            return self.update(identity, status='cancelled', message='已取消；已完成成片仍可下载。')

    def work(self):
        while not self.shutting_down.is_set():
            try:identity,stop,run_id=self.pending.get(timeout=.5)
            except queue.Empty:continue
            try:
                with self.lock:
                    if stop.is_set():continue
                    job=self.update_run(identity,run_id,status='rendering',message='准备素材')
                config=job['config'];assets=self.assets();attempt=uuid.uuid4().hex[:10]
                if config['mode']=='ai':
                    story=config.get('ai_plan')
                    if job.get('analysis_only') or not story or story.get('input_key')!=request_key(config,assets):
                        def analysis_progress(fraction,message):
                            if stop.is_set():raise Cancelled()
                            self.update_run(identity,run_id,progress=round(fraction*20,1),message=message)
                        story=analyze(self.ai_settings,config,assets,self.root/'renders'/identity/attempt/'analysis',stop,analysis_progress)
                    config['ai_plan']=story
                    config['narration']['text']=story['narration']
                    config['transition']='none'
                    self.update_run(identity,run_id,config=config,message='AI 分镜与旁白台词已就绪')
                    if job.get('analysis_only'):
                        with self.lock:
                            if stop.is_set():raise Cancelled()
                            self.update_run(identity,run_id,status='draft',progress=100,message='AI 方案已生成，可修改分镜和台词，再开始剪辑。')
                        continue
                config=self.prepare_narration(identity,run_id,config,stop)
                entries=config.get('variant_audio') or []
                results=[];last_write=[0.0]
                for variant in range(config['count']):
                    effective=json.loads(json.dumps(config))
                    if variant<len(entries):
                        entry=entries[variant]
                        effective['voice_id']=entry['audio']
                        effective['subtitle_id']=entry['subtitle'] if config['narration'].get('apply_subtitle',True) else None
                        effective['narration']['text']=entry['text']
                    elif config['mode']=='ai' and config['ai_brief'].get('script_language')=='hu-HU':
                        effective['narration']['text']=config['ai_plan']['variants'][variant]['narration']
                    assets=self.assets()
                    def progress(fraction,message):
                        stamp=time.monotonic()
                        if stamp-last_write[0]>=.3 or fraction>=1:
                            with self.lock:
                                if stop.is_set():raise Cancelled()
                                self.update_run(identity,run_id,progress=round(20+(variant+fraction)/config['count']*80,1),message=f'第 {variant+1}/{config["count"]} 条 · {message}')
                            last_write[0]=stamp
                    directory=self.root/'renders'/identity/attempt/f'{variant+1:03d}'
                    result=Renderer(stop,progress).render(effective,assets,variant,directory)
                    result['name']=f'{job["name"]}_{variant+1:03d}.mp4';result['review']='pending'
                    if config['mode']=='ai':
                        result['story_title']=config['ai_plan']['variants'][variant]['title']
                    result['narration']=effective['narration']['text']
                    if variant<len(entries):
                        result['voice']=entries[variant]['voice']
                    results.append(result);self.update_run(identity,run_id,results=list(results))
                with self.lock:
                    if stop.is_set():raise Cancelled()
                    self.update_run(identity,run_id,status='completed',progress=100,message=f'已生成 {len(results)} 条视频')
            except Cancelled:
                with self.lock:
                    if self.get('jobs',identity).get('run_id')==run_id:self.update(identity,status='cancelled',message='已取消；已完成成片仍可下载。')
            except Exception as error:
                with self.lock:
                    if self.get('jobs',identity).get('run_id')==run_id:
                        self.update(identity,status='cancelled' if stop.is_set() else 'failed',message='已取消。' if stop.is_set() else str(error)[-3000:])
                if not stop.is_set():traceback.print_exc()
            finally:self.pending.task_done()

    def shutdown(self):
        self.shutting_down.set()
        for event in self.stops.values():
            event.set()
        self.worker.join(timeout=5)
        self.instance_lock.close()


class Handler(BaseHTTPRequestHandler):
    server_version = 'LocalMixcut/1.0'
    protocol_version = 'HTTP/1.1'

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError):
            # Browsers routinely abort media preloads or close keep-alive sockets.
            self.close_connection = True

    @property
    def app(self):
        return self.server.app

    def log_message(self, format, *args):
        # Avoid dumping original names or user content into console logs.
        pass

    def respond(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def json_body(self):
        length = int(self.headers.get('Content-Length', '0'))
        if not 0 < length <= 1024*1024:
            raise ValueError('请求体大小不正确。')
        value = json.loads(self.rfile.read(length))
        if not isinstance(value, dict):
            raise ValueError('请求体须为对象。')
        return value

    def safe_request(self, mutate=False):
        host = self.headers.get('Host', '').lower()
        allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
        if host not in allowed:
            self.respond(403, {'error': '仅接受本机访问。'})
            self.close_connection = True
            return False
        origin = self.headers.get('Origin')
        if origin and origin not in {f'http://{value}' for value in allowed}:
            self.respond(403, {'error': '不接受跨站请求。'})
            self.close_connection = True
            return False
        if mutate and not secrets.compare_digest(self.headers.get('X-Mixcut-Token', ''), self.app.token):
            self.respond(403, {'error': '会话已过期，请刷新页面。'})
            self.close_connection = True
            return False
        return True

    def serve_file(self, path, download=None):
        path = Path(path)
        if not path.is_file():
            self.respond(404, {'error': '文件不存在。'})
            return
        size = path.stat().st_size
        start, end, status = 0, size-1, 200
        value = self.headers.get('Range')
        if value:
            match = re.fullmatch(r'bytes=(\d*)-(\d*)', value.strip())
            if not match or not any(match.groups()):
                self.send_error(416)
                return
            first, last = match.groups()
            if first:
                start = int(first)
                end = min(int(last), size-1) if last else size-1
            else:
                start = max(0, size-int(last))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header('Content-Type', mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
        self.send_header('Content-Length', str(max(0, end-start+1)))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-cache')
        if status == 206:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        if download:
            self.send_header('Content-Disposition', "attachment; filename*=UTF-8''"+urllib.parse.quote(download))
        self.end_headers()
        if self.command == 'HEAD':
            return
        with path.open('rb') as file:
            file.seek(start)
            remaining = end-start+1
            while remaining > 0:
                chunk = file.read(min(1024*1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self.safe_request():
            return
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            if path == '/api/env':
                try:
                    binary('ffmpeg'); binary('ffprobe')
                    ready = True
                except ValueError:
                    ready = False
                self.respond(200, {'token': self.app.token, 'ffmpeg': ready, 'version': '1.5.9', 'local': True,
                                   'ai_max_assets': MAX_ASSETS})
            elif path == '/api/ai/settings':
                self.respond(200,self.app.ai_settings.public())
            elif path == '/api/caption-styles':
                self.respond(200, {'styles': STYLES, 'emojis': []})
            elif path == '/api/voices':
                self.respond(200, voices())
            elif path == '/api/assets':
                self.respond(200, [self.app.public_asset(a) for a in self.app.assets()])
            elif path == '/api/jobs':
                self.respond(200, [self.app.public_job(j) for j in self.app.jobs()])
            elif match := re.fullmatch(r'/api/assets/([a-f0-9]{32})/file', path):
                self.serve_file(self.app.get('assets', match[1])['path'])
            elif match := re.fullmatch(r'/api/assets/([a-f0-9]{32})/thumbnail', path):
                self.serve_file(self.app.thumbnail(match[1]))
            elif match := re.fullmatch(r'/emoji/([a-z]+)\.png', path):
                if match[1] not in CATALOG:
                    raise ValueError('Emoji 不存在。')
                self.serve_file(ROOT/'static'/'emoji'/(match[1]+'.png'))
            elif match := re.fullmatch(r'/caption-previews/([a-z]+)\.mp4', path):
                if match[1] not in STYLE_IDS:
                    raise ValueError('字幕样例不存在。')
                self.serve_file(ROOT/'static'/'caption-previews'/(match[1]+'.mp4'))
            elif match := re.fullmatch(r'/api/jobs/([a-f0-9]{32})', path):
                self.respond(200, self.app.public_job(self.app.get('jobs', match[1])))
            elif match := re.fullmatch(r'/api/jobs/([a-f0-9]{32})/results/(\d+)/(video|cover|timeline)', path):
                job = self.app.get('jobs', match[1])
                index = int(match[2])
                if index >= len(job['results']):
                    raise ValueError('成片不存在。')
                item = job['results'][index]
                field = {'video': 'filename', 'cover': 'cover', 'timeline': 'timeline'}[match[3]]
                self.serve_file(item[field], item['name'] if 'download' in query else None)
            elif match := re.fullmatch(r'/api/jobs/([a-f0-9]{32})/download.zip', path):
                job = self.app.get('jobs', match[1])
                if not job['results']:
                    raise ValueError('暂无可下载成片。')
                # Unique temporary ZIP avoids concurrent downloads racing over the same file.
                archive = self.app.root/'renders'/job['id']/f'download-{uuid.uuid4().hex}.zip'
                try:
                    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_STORED, allowZip64=True) as z:
                        for index, item in enumerate(job['results']):
                            z.write(item['filename'], f'video_{index+1:03d}.mp4')
                            z.write(item['timeline'], f'timeline_{index+1:03d}.json')
                            folder = Path(item['filename']).parent
                            for name in ('captions.ass','captions.srt','captions-meta.json'):
                                if (folder/name).is_file():
                                    z.write(folder/name,f'captions_{index+1:03d}/'+name)
                        z.writestr('CREDITS.txt','Emoji graphics: Twemoji by Twitter, Inc. and other contributors.\n'
                                   'Source: https://github.com/twitter/twemoji\nLicense: CC BY 4.0, https://creativecommons.org/licenses/by/4.0/\n')
                        z.writestr('task.json', json.dumps(self.app.public_job(job), ensure_ascii=False, indent=2))
                    self.serve_file(archive, job['name']+'.zip')
                finally:
                    archive.unlink(missing_ok=True)
            elif path in ('/', '/index.html', '/app.js', '/style.css'):
                self.serve_file(ROOT/'static'/('index.html' if path == '/' else path[1:]))
            elif path == '/voice-demo/Casey-preview.mp3':
                self.serve_file(ROOT/'voice-demo'/'Casey-preview.mp3', 'Casey-preview.mp3' if 'download' in query else None)
            elif path.startswith('/audition/'):
                audition = (ROOT/'voice-audition').resolve()
                target = (audition/path[len('/audition/'):]).resolve()
                if audition not in target.parents or target.suffix.lower() not in ('.html', '.wav', '.mp3', '.srt', '.json', '.png', '.jpg'):
                    self.respond(404, {'error': '试听文件不存在。'})
                elif not target.is_file():
                    self.respond(404, {'error': '试听文件不存在。'})
                else:
                    self.serve_file(target)
            elif path == '/favicon.ico':
                self.send_response(204)
                self.send_header('Content-Length', '0')
                self.end_headers()
            else:
                self.respond(404, {'error': '页面不存在。'})
        except (ValueError, TypeError, KeyError) as error:
            self.respond(400, {'error': str(error)})
        except ConnectionError:
            pass
        except Exception:
            traceback.print_exc()
            self.respond(500, {'error': '本地服务错误，详见终端。'})

    def do_POST(self):
        if not self.safe_request(mutate=True):
            return
        try:
            path = urllib.parse.urlparse(self.path).path
            if path == '/api/upload':
                self.upload()
                return
            payload = self.json_body()
            if path == '/api/jobs':
                self.respond(201, self.app.public_job(self.app.create_job(payload)))
            elif path == '/api/ai/settings':
                self.respond(200,self.app.ai_settings.save(payload))
            elif path == '/api/ai/test':
                self.respond(200,vision_probe(self.app.ai_settings))
            elif path == '/api/speech':
                self.respond(201, self.app.create_speech(payload))
            elif path == '/api/captions/inspect':
                config = validate_config(payload.get('config', {}), self.app.assets())
                if config['subtitle_id']:
                    asset = self.app.get('assets', config['subtitle_id'])
                    text = validate_srt(asset['path'])
                else:
                    sample = str(payload.get('sample', 'This gift made my day!'))[:1000].strip()
                    text = '1\n00:00:00,000 --> 00:00:04,000\n'+sample+'\n'
                cues = inspect_cues(text, config)
                self.respond(200, {'cues': cues[:100], 'total': len(cues),
                                   'matched': sum(bool(cue['emoji_id']) for cue in cues)})
            elif path == '/api/plan':
                assets=self.app.assets()
                config = validate_config(payload.get('config', {}), assets)
                limit=8 if config['mode']=='ai' and payload.get('all_variants') is True else 3
                self.respond(200, [make_plan(config, assets, i) for i in range(min(config['count'], limit))])
            elif match := re.fullmatch(r'/api/jobs/([a-f0-9]{32})/(save|start|analyze|attach|cancel|review)', path):
                identity, action = match.groups()
                if action == 'save':
                    with self.app.lock:
                        job = self.app.get('jobs', identity)
                        if job['status'] in ACTIVE:
                            raise ValueError('生成过程中无法修改任务。')
                        config = validate_config(payload.get('config', {}), self.app.assets())
                        title = str(payload.get('name', '')).strip()[:100] or job['name']
                        job = self.app.update(identity, name=title, config=config)
                elif action in ('start','analyze'):
                    job = self.app.start(identity,analysis_only=action=='analyze')
                elif action == 'attach':
                    job=self.app.attach_assets(identity,payload.get('asset_ids'))
                elif action == 'cancel':
                    job = self.app.cancel(identity)
                else:
                    with self.app.lock:
                        job = self.app.get('jobs', identity)
                        index = int(payload.get('index', -1))
                        if not 0 <= index < len(job['results']) or payload.get('review') not in ('pending', 'approved', 'rejected'):
                            raise ValueError('审片参数无效。')
                        job['results'][index]['review'] = payload['review']
                        job = self.app.update(identity, results=job['results'])
                self.respond(200, self.app.public_job(job))
            else:
                self.respond(404, {'error': '接口不存在。'})
        except (ValueError, TypeError, KeyError) as error:
            self.close_connection = True
            self.respond(400, {'error': str(error)})
        except ConnectionError:
            pass
        except Exception:
            self.close_connection = True
            traceback.print_exc()
            self.respond(500, {'error': '本地服务错误，详见终端。'})

    def upload(self):
        task_id=self.headers.get('X-Task-Id')
        if task_id:
            task=self.app.get('jobs',task_id)
            if task['status'] in ACTIVE:raise ValueError('生成期间不能上传任务素材。')
        try:
            name = base64.b64decode(self.headers.get('X-Filename', ''), validate=True).decode('utf-8')
        except Exception:
            raise ValueError('文件名编码错误。')
        name = name.replace('\\', '/').rsplit('/', 1)[-1][:200]
        suffix = Path(name).suffix.lower()
        length = int(self.headers.get('Content-Length', '0'))
        if not 0 < length <= 20*1024**3:
            raise ValueError('单个文件大小须在 0–20 GB 之间。')
        if suffix in VIDEO_EXT:
            kind = 'video'
        elif suffix in IMAGE_EXT:
            kind = 'image'
        elif suffix in AUDIO_EXT:
            kind = 'audio'
        elif suffix == '.srt':
            kind = 'subtitle'
        else:
            raise ValueError('不支持该文件类型。')
        if kind == 'subtitle' and length > 5*1024**2:
            raise ValueError('SRT 字幕最大 5 MB。')
        if shutil.disk_usage(self.app.root).free < length + 512*1024**2:
            raise ValueError('磁盘剩余空间不足，请先释放空间。')
        identity = uuid.uuid4().hex
        path = self.app.root/'uploads'/(identity+suffix)
        checksum = hashlib.sha256()
        registered=False
        try:
            with path.open('wb') as file:
                remaining = length
                while remaining:
                    chunk = self.rfile.read(min(1024*1024, remaining))
                    if not chunk:
                        raise ValueError('文件上传中断。')
                    file.write(chunk)
                    checksum.update(chunk)
                    remaining -= len(chunk)
            if kind == 'subtitle':
                validate_srt(path)
                info = {'duration': 0, 'width': 0, 'height': 0, 'has_audio': False, 'has_video': False}
            else:
                info = probe(path)
                if kind in ('video', 'image') and not info['has_video']:
                    raise ValueError('该文件没有可用的视频画面。')
                if kind == 'audio' and not info['has_audio']:
                    raise ValueError('该文件没有可用音轨。')
                if kind in ('video', 'audio') and info['duration'] <= 0:
                    raise ValueError('该文件没有有效时长。')
            asset = {'id': identity, 'name': name, 'kind': kind, 'path': str(path), 'bytes': length,
                     'sha256': checksum.hexdigest(), 'created_at': now(), **info}
            if task_id:asset['task_id']=task_id
            with self.app.lock:
                if task_id and self.app.get('jobs',task_id)['status'] in ACTIVE:raise ValueError('任务已开始生成，请稍后上传。')
                self.app.save('assets', asset);registered=True
                if task_id:self.app.attach_assets(task_id,[identity])
            self.respond(201, self.app.public_asset(asset))
        except Exception:
            if not registered:path.unlink(missing_ok=True)
            raise


def main():
    parser = argparse.ArgumentParser(description='Local batch video mixing app')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data-dir', type=Path, default=ROOT/'data')
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    try:
        app = App(args.data_dir, session_token=os.environ.pop('MIXCUT_SESSION_TOKEN', None))
    except ValueError as error:
        runtime = args.data_dir/'runtime.json'
        if runtime.is_file():
            url = json.loads(runtime.read_text(encoding='utf-8'))['url']
            print(f'Already running: {url}', flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            return
        raise SystemExit(str(error))
    server = None
    for port in range(args.port, args.port+20):
        try:
            server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
            break
        except OSError:
            continue
    if not server:
        app.shutdown()
        raise SystemExit('No available localhost port.')
    server.app = app
    url = f'http://127.0.0.1:{server.server_port}'
    (app.root/'runtime.json').write_text(json.dumps({'url': url}), encoding='utf-8')
    print(f'Local Mixcut: {url}\nData: {app.root}\nPress Ctrl+C to stop.', flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=.2)
    except KeyboardInterrupt:
        pass
    finally:
        app.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
