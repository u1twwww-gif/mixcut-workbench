"""Isolated optional neural voice runtime; no imports added to the web server."""
import json
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT/'voice-runtime'))
from piper import PiperVoice, SynthesisConfig


def main():
    if sys.argv[1] == '--check':
        print(json.dumps({'ok': True}))
        return
    request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    if request['voice'] != 'piper:en_US-joe-medium':
        raise ValueError('Unsupported neural voice')
    model = PiperVoice.load(ROOT/'models'/'en_US-joe-medium.onnx')
    config = SynthesisConfig(length_scale=1/(1+.1*int(request['rate'])))
    for segment in request['segments']:
        with wave.open(segment['path'], 'wb') as output:
            model.synthesize_wav(segment['text'], output, syn_config=config)
    print(json.dumps({'ok': True}))


if __name__ == '__main__':
    main()
