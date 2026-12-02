"""IndexTTS2 zero-shot clone worker.

Stays resident so the 3.3 GB GPT + 2.2 GB w2v-BERT checkpoints load once per app run.
Protocol: one JSON request per line on stdin, one JSON result per line on stdout.

    {"spk": "<reference wav>", "text": "...", "out": "<output wav>"}
    -> {"ok": true, "duration": 8.7, "engine": "indextts2-clone"}
"""
import contextlib
import json
import os
import sys
import time
import traceback
import wave
from pathlib import Path

root_override=os.environ.get('MIXCUT_INDEXTTS_DIR')
if not root_override:
    raise SystemExit('Set MIXCUT_INDEXTTS_DIR to your installed IndexTTS2 project.')
ROOT=Path(root_override).resolve()
if not (ROOT/'checkpoints'/'config.yaml').is_file():
    raise SystemExit('IndexTTS2 checkpoints are missing.')
if (ROOT/'.mixcut-ready-v2').is_file():
    os.environ['HF_HUB_OFFLINE']='1'
    os.environ['TRANSFORMERS_OFFLINE']='1'
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

_engine = None


def engine():
    global _engine
    if _engine is None:
        from indextts.infer_v2 import IndexTTS2
        _engine = IndexTTS2(cfg_path=str(ROOT / 'checkpoints' / 'config.yaml'),
                            model_dir=str(ROOT / 'checkpoints'), use_fp16=True,use_cuda_kernel=False)
    return _engine


def duration_of(path):
    with wave.open(str(path), 'rb') as source:
        return source.getnframes() / source.getframerate()


def handle(request):
    speaker = Path(request['spk'])
    if not speaker.is_file():
        raise ValueError('参考音频不存在：' + str(speaker))
    output = Path(request['out'])
    output.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    # IndexTTS2 prints progress/timings; keep stdout clean for the JSON protocol.
    with contextlib.redirect_stdout(sys.stderr):
        engine().infer(spk_audio_prompt=str(speaker), text=request['text'], output_path=str(output), verbose=False)
    return {'ok': True, 'duration': round(duration_of(output), 3), 'engine': 'indextts2-clone',
            'seconds': round(time.time() - started, 2)}


def main():
    if '--check' in sys.argv:
        try:
            with contextlib.redirect_stdout(sys.stderr):
                engine()
            print(json.dumps({'ok': True, 'root': str(ROOT)}))
        except Exception as error:  # noqa: BLE001
            print(json.dumps({'ok': False, 'error': str(error)[:300]}))
            sys.exit(1)
        return
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            result = handle(json.loads(line))
        except Exception as error:  # noqa: BLE001
            result = {'ok': False, 'error': str(error)[:500]}
            print(traceback.format_exc()[-1000:], file=sys.stderr)
        sys.stdout.write(json.dumps(result, ensure_ascii=False) + '\n')
        sys.stdout.flush()


if __name__ == '__main__':
    main()
