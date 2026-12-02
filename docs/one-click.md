# Windows 一键安装与配音

## 第一次打开

1. 解压到自己可写且路径不含中文的目录，如 C:\MixCut。不要在 ZIP 里直接运行。
2. 双击 **Setup-and-Start.cmd**。安装器复用可用的本机工具，缺少时下载 Python 3.11 和 FFmpeg；同时准备 Ava、Andrew、Brian 及匈牙利语所需的联网语音客户端。
3. 要使用离线 Casey，先阅读窗口里的模型条款，再在提示时输入 **YES**。按回车跳过也能剪辑、导入配音和使用联网音色。首次下载较大，建议至少预留 30 GB 磁盘空间并使用 NVIDIA GPU。
4. 完成后打开工作台。后续仍双击同一个启动器，会复用安装目录里的下载。选择 Casey 时关闭「每条随机音色」。

完整安装的第一次需要联网。Casey 的模型下载和缓存完成后，本机推理不发送台词。Ava、Andrew、Brian、Noémi、Tamás 仍是联网语音，走第三方服务；网络可用性和使用条款以服务为准。视频本身可以离线剪辑。

## 试听

- 包内的 [Casey 原始试听](../voice-demo/Casey-preview.mp3) 即开即听，不需要运行模型。
- 双击 **Generate-Auditions.cmd**，使用内置示例台词生成其他已支持联网音色的试听。脚本不会读取现有项目、配音或密钥，也不会把生成的试听加入公开仓库。生成结果保存在本机的 voice-audition/，下次可离线重放。

## 不走全量安装

在终端运行 **.\Setup-and-Start.cmd -CoreOnly** 可跳过 IndexTTS2。已有 Python 和 FFmpeg 的用户也可以直接运行 **python server.py**。要查看准备计划而不下载或启动，可用 **.\Setup-and-Start.cmd -Plan**。

## 来源与许可范围

- [IndexTTS2 v2.0.0 源码](https://github.com/index-tts/index-tts/tree/830f6f8f94a51fea23ab1d639027a86200075a4e) 与 [IndexTTS2 官方权重](https://huggingface.co/IndexTeam/IndexTTS-2/tree/740dcaff396282ffb241903d150ac011cd4b1ede) 均从上游下载，保留所附许可；并非以本项目的 MIT 许可证重新分发。
- 辅助模型按官方推理代码的要求获取：[w2v-bert-2.0](https://huggingface.co/facebook/w2v-bert-2.0)、[MaskGCT](https://huggingface.co/amphion/MaskGCT)、[CAMPPlus](https://huggingface.co/funasr/campplus) 和 [BigVGAN](https://huggingface.co/nvidia/bigvgan_v2_22khz_80band_256x)。各自的条款同样适用。
- Casey 是以 [Qwen VoiceDesign](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign) 生成的原创合成样例，不是特定真人的录音。包内的 WAV 和 MP3 是同一音频，分别用作本机参考与试听，不是模型权重。
- [uv](https://github.com/astral-sh/uv/releases/tag/0.13.1) 和 [FFmpeg Windows 构建](https://www.gyan.dev/ffmpeg/builds/) 只按需下载；仓库不附带它们的二进制。

## 如果卡在安装阶段

首次下载安装还可能包括 PyTorch/CUDA 依赖。下载失败时，重开启动器可复用缓存；请勿删除任务数据目录。使用受限制的网络时，先确认 GitHub、Hugging Face、PyPI 和 PyTorch 软件源可访问。安装器会尝试复用 Windows 已配置的 HTTPS 代理；也可以仅在启动它的终端设置 HTTPS_PROXY。若生成 Casey 太慢，可以先用短稿测试，或改用联网音色。
