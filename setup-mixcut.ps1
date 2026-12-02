param([switch]$CoreOnly, [switch]$NoLaunch, [switch]$Plan, [switch]$Auditions)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = $PSScriptRoot
$runtime = Join-Path $root '.mixcut-runtime'
$index = Join-Path $runtime 'index-tts2'
$sourceCommit = '830f6f8f94a51fea23ab1d639027a86200075a4e'
$uvUrl = 'https://releases.astral.sh/github/uv/releases/download/0.13.1/uv-x86_64-pc-windows-msvc.zip'
$ffmpegUrl = 'https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.1-essentials_build.zip'
if ($Plan) {
    [pscustomobject]@{ platform='Windows x64'; source=$sourceCommit; upstream='IndexTeam/IndexTTS-2'
        runtime='.mixcut-runtime'; base='Python 3.11, FFmpeg, FFprobe, edge-tts'
        licensePrompt=(-not $CoreOnly); synthesizeDemo=[bool]$Auditions } | ConvertTo-Json
    exit 0
}
if (-not [Environment]::Is64BitOperatingSystem -or $env:PROCESSOR_ARCHITECTURE -ne 'AMD64') {
    throw 'This installer targets Windows x64.'
}
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$env:PYTHONUTF8 = '1'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $runtime 'python'
$env:UV_CACHE_DIR = Join-Path $runtime 'cache'
$env:HF_HUB_DISABLE_IMPLICIT_TOKEN = '1'
$env:UV_NO_PROGRESS = '1'
if (-not $env:UV_HTTP_TIMEOUT) { $env:UV_HTTP_TIMEOUT = '120' }
New-Item -Type Directory -Path $runtime -Force | Out-Null
$lock = [IO.File]::Open((Join-Path $runtime 'install.lock'),'OpenOrCreate','ReadWrite','None')
# Forward the active Windows HTTPS proxy to subprocesses that only read
# environment variables. An explicit shell proxy takes precedence.
$inheritedHttpsProxy = $false
if (-not ($env:HTTPS_PROXY -or $env:ALL_PROXY)) {
    try {
        $target = [Uri]'https://huggingface.co/'
        $systemProxy = [Net.WebRequest]::GetSystemWebProxy()
        if (-not $systemProxy.IsBypassed($target)) {
            $proxy = $systemProxy.GetProxy($target)
            if ($proxy -and $proxy -ne $target -and -not $proxy.UserInfo -and $proxy.Scheme -in @('http','https')) {
                $env:HTTPS_PROXY = $proxy.GetLeftPart([UriPartial]::Authority)
                $inheritedHttpsProxy = $true
            }
        }
    } catch {
        # Manual HTTPS_PROXY remains available if auto-detection fails.
    }
}
function Run($exe, [array]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "$exe exited with code $LASTEXITCODE." }
}
function Download($url, $file, $sha) {
    if ((Test-Path -LiteralPath $file -PathType Leaf) -and ((Get-FileHash -LiteralPath $file).Hash -eq $sha)) { return }
    $temp = "$file.part"
    Write-Host "Downloading $url"
    Invoke-WebRequest -Uri $url -UseBasicParsing -OutFile $temp -TimeoutSec 300
    if ((Get-FileHash -LiteralPath $temp).Hash -ne $sha) { throw "Checksum failed for $url" }
    Move-Item -LiteralPath $temp -Destination $file -Force
}
try {
    $uv = Get-Command uv.exe -ErrorAction SilentlyContinue
    if ($uv) { $uvExe = $uv.Source }
    else {
        $uvDir = Join-Path $runtime 'uv'
        $uvExe = Join-Path $uvDir 'uv.exe'
        if (-not (Test-Path -LiteralPath $uvExe -PathType Leaf)) {
            $zip = Join-Path $runtime 'uv.zip'
            Download $uvUrl $zip '3b2661a463a5baea7f5076ea2b25ab71d77f36a6c0d809e5350651792f80a672'
            Expand-Archive -LiteralPath $zip -DestinationPath $uvDir -Force
            $found = Get-ChildItem -LiteralPath $uvDir -Filter 'uv.exe' -File -Recurse | Select-Object -First 1
            if ($found -and $found.FullName -ne $uvExe) { Copy-Item -LiteralPath $found.FullName -Destination $uvExe }
        }
        if (-not (Test-Path -LiteralPath $uvExe -PathType Leaf)) { throw 'Cannot find the downloaded uv.exe.' }
    }
    $savedPreference=$ErrorActionPreference
    try {
        $ErrorActionPreference='Continue'
        $python = (& $uvExe python find --no-python-downloads 3.11 2>$null | Select-Object -Last 1)
    } finally { $ErrorActionPreference=$savedPreference }
    if (-not $python -or -not (Test-Path -LiteralPath $python -PathType Leaf)) {
        Run $uvExe @('python','install','--no-bin','3.11')
        $python = (& $uvExe python find --managed-python --no-python-downloads 3.11 | Select-Object -Last 1)
    }
    if (-not $python -or -not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Python 3.11 was not found.' }
    $ff = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    $fp = Get-Command ffprobe.exe -ErrorAction SilentlyContinue
    if ($ff -and $fp) {
        $env:MIXCUT_FFMPEG = $ff.Source
        $env:MIXCUT_FFPROBE = $fp.Source
    } else {
        $ffdir = Join-Path $runtime 'ffmpeg'
        $bin = Join-Path $ffdir 'ffmpeg-9.1-essentials_build\bin'
        $env:MIXCUT_FFMPEG = Join-Path $bin 'ffmpeg.exe'
        $env:MIXCUT_FFPROBE = Join-Path $bin 'ffprobe.exe'
        if (-not ((Test-Path $env:MIXCUT_FFMPEG -PathType Leaf) -and (Test-Path $env:MIXCUT_FFPROBE -PathType Leaf))) {
            $zip = Join-Path $runtime 'ffmpeg.zip'
            Download $ffmpegUrl $zip 'b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd'
            Expand-Archive -LiteralPath $zip -DestinationPath $ffdir -Force
        }
        $env:PATH = "$bin;$env:PATH"
    }
    Run $env:MIXCUT_FFMPEG @('-version')
    Run $env:MIXCUT_FFPROBE @('-version')
    $online = Join-Path $root 'online-runtime'
    if (-not (Test-Path -LiteralPath (Join-Path $online 'edge_tts\__init__.py') -PathType Leaf)) {
        Run $uvExe @('pip','install','--python',$python,'--target',$online,'-r',(Join-Path $root 'requirements-online.txt'))
    }
    $env:MIXCUT_INDEXTTS_DIR = $index
    $env:MIXCUT_INDEXTTS_PYTHON = Join-Path $index '.venv\Scripts\python.exe'
    $ready = Join-Path $index '.mixcut-ready-v2'
    $indexReady = (Test-Path -LiteralPath $ready -PathType Leaf) -and
        (Test-Path -LiteralPath $env:MIXCUT_INDEXTTS_PYTHON -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path $index 'checkpoints\gpt.pth') -PathType Leaf)
    if (-not $CoreOnly -and -not $indexReady) {
        Write-Host 'Optional Casey voice: several GB of models plus Python/CUDA dependencies.'
        Write-Host 'Recommended: an NVIDIA GPU and at least 30 GB free for first installation.'
        Write-Host 'Model terms: https://huggingface.co/IndexTeam/IndexTTS-2/blob/main/LICENSE_ZH.txt'
        Write-Host 'Auxiliary model origins and terms: docs/one-click.md'
        if ((Read-Host 'After reviewing the upstream terms, type YES to install Casey, or press Enter to skip') -ceq 'YES') {
            if ($index -match '[^\x00-\x7F]') { throw 'For IndexTTS2 on Windows, move the folder to an ASCII-only path, e.g. C:\MixCut.' }
            if (-not (Test-Path -LiteralPath (Join-Path $index 'uv.lock') -PathType Leaf)) {
                $src = Join-Path $runtime 'index-source.zip'
                $url = "https://codeload.github.com/index-tts/index-tts/zip/$sourceCommit"
                $archiveOK = $false
                if (-not (Test-Path -LiteralPath $index)) {
                    try {
                        Download $url $src '8b53c22ae323381652e55a3820674635b7cc255a08d4ef47da2c1393e5261f80'
                        Expand-Archive -LiteralPath $src -DestinationPath $runtime -Force
                        Move-Item -LiteralPath (Join-Path $runtime "index-tts-$sourceCommit") -Destination $index
                        $archiveOK = $true
                    } catch {
                        Write-Warning 'The GitHub ZIP endpoint was not accessible; trying Git if installed.'
                    }
                }
                if (-not $archiveOK) {
                    $git = Get-Command git.exe -ErrorAction SilentlyContinue
                    if (-not $git) { throw 'GitHub ZIP download failed. Retry on another network or install Git for the fallback; -CoreOnly still works.' }
                    if (-not (Test-Path -LiteralPath $index)) {
                        Run $git.Source @('init',$index)
                    } elseif (-not (Test-Path -LiteralPath (Join-Path $index '.git') -PathType Container)) {
                        throw 'An incomplete IndexTTS2 source directory exists; move it aside and retry.'
                    }
                    Run $git.Source @('-C',$index,'-c','http.version=HTTP/1.1','fetch','--depth=1','https://github.com/index-tts/index-tts.git',$sourceCommit)
                    Run $git.Source @('-C',$index,'checkout','--detach',$sourceCommit)
                }
                if (-not (Test-Path -LiteralPath (Join-Path $index 'uv.lock') -PathType Leaf)) { throw 'The IndexTTS2 dependency lockfile is missing.' }
            }
            Run $uvExe @('sync','--project',$index,'--frozen','--python',$python)
            Run $env:MIXCUT_INDEXTTS_PYTHON @((Join-Path $root 'setup-models.py'),$index)
            Set-Content -LiteralPath $ready -Value $sourceCommit -Encoding ASCII
            $indexReady = $true
        }
    }
    if ($indexReady) {
        $ref = Join-Path $root 'models\cloned-voices\Casey.wav'
        New-Item -Type Directory -Path (Split-Path -Parent $ref) -Force | Out-Null
        if (-not (Test-Path -LiteralPath $ref -PathType Leaf)) {
            Copy-Item -LiteralPath (Join-Path $root 'voice-demo\Casey-reference.wav') -Destination $ref
        }
    } else {
        Remove-Item Env:MIXCUT_INDEXTTS_DIR,Env:MIXCUT_INDEXTTS_PYTHON -ErrorAction SilentlyContinue
        Write-Host 'Casey was skipped; online and imported audio remain available.'
    }
    Write-Host "Core ready. IndexTTS2 ready: $indexReady"
    if ($Auditions) { Run $python @((Join-Path $root 'generate-auditions.py')) }
} finally {
    $lock.Dispose()
    if ($inheritedHttpsProxy) { Remove-Item Env:HTTPS_PROXY -ErrorAction SilentlyContinue }
}
if (-not $NoLaunch) { Run $python @((Join-Path $root 'server.py')) }
