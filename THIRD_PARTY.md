# 第三方组件

本仓库只分发应用源码、文档与使用合成素材制作的演示图和字幕短片。以下工具、Python 包、模型及语音参考文件不随仓库分发，另行获得时以各自上游许可证和适用条款为准。

| 组件 | 用途 | 上游 |
| --- | --- | --- |
| FFmpeg / FFprobe | 探测、抽帧、渲染和音视频封装 | [FFmpeg 法律说明](https://ffmpeg.org/legal.html) |
| edge-tts | 可选联网语音客户端 | [edge-tts](https://github.com/rany2/edge-tts) |
| IndexTTS2 | 可选本地参考音色推理 | [IndexTTS](https://github.com/index-tts/index-tts) |
| Windows System.Speech | 旧版可选接口 | [Microsoft API 文档](https://learn.microsoft.com/dotnet/api/system.speech.synthesis.speechsynthesizer) |
| Piper、Kokoro | 源码中保留的旧版可选适配器 | [Piper](https://github.com/OHF-Voice/piper1-gpl)、[Kokoro ONNX](https://github.com/thewh1teagle/kokoro-onnx) |

仓库不附带 Windows 字体、语音服务账号、示例用户媒体或模型权重。生成并公开发布媒体前，请核对素材、音色及所选服务的使用权和条款。
