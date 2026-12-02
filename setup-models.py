"""Fetch the primary checkpoint and the auxiliary files used by IndexTTS 2."""
import os
from pathlib import Path
import sys

index=Path(sys.argv[1]).resolve()
model=index/'checkpoints'
cache=model/'hf_cache'
os.environ['HF_HUB_CACHE']=str(cache)
os.environ['HF_HUB_DISABLE_IMPLICIT_TOKEN']='1'
# These public downloads use ordinary HTTPS, so a configured proxy and
# interrupted/shallow-resumable transfers work without the optional Xet client.
os.environ.setdefault('HF_HUB_DISABLE_XET','1')
os.environ.setdefault('HF_HUB_ETAG_TIMEOUT','35')
os.environ.setdefault('HF_HUB_DOWNLOAD_TIMEOUT','90')
from huggingface_hub import snapshot_download, hf_hub_download

snapshot_download('IndexTeam/IndexTTS-2',revision='740dcaff396282ffb241903d150ac011cd4b1ede',
                  local_dir=str(model),token=False,allow_patterns=[
    'LICENSE.txt','LICENSE_ZH.txt','README.md','config.yaml','bpe.model','feat1.pt','feat2.pt',
    'gpt.pth','s2mel.pth','wav2vec2bert_stats.pt','qwen0.6bemo4-merge/*',
])
aux={
 'facebook/w2v-bert-2.0':('config.json','preprocessor_config.json','model.safetensors'),
 'amphion/MaskGCT':('semantic_codec/model.safetensors',),
 'funasr/campplus':('campplus_cn_common.bin',),
 'nvidia/bigvgan_v2_22khz_80band_256x':('config.json','bigvgan_generator.pt'),
}
for repo,files in aux.items():
    for filename in files:
        print('Caching',repo,filename,flush=True)
        hf_hub_download(repo,filename,cache_dir=str(cache),token=False)
        hf_hub_download(repo,filename,cache_dir=str(cache),token=False,local_files_only=True)
for name in ('config.yaml','gpt.pth','s2mel.pth','qwen0.6bemo4-merge/model.safetensors','LICENSE_ZH.txt'):
    path=model/name
    if not path.is_file() or not path.stat().st_size:raise RuntimeError('Missing checkpoint component: '+name)
print('IndexTTS2 primary and auxiliary files downloaded and readable from the local cache.')
