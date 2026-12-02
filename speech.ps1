param([Parameter(Mandatory=$true)][string]$RequestFile)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$mixcutRequest = Get-Content -LiteralPath $RequestFile -Raw -Encoding UTF8 | ConvertFrom-Json
Add-Type -AssemblyName System.Speech
$mixcutSynth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  $mixcutVoices = @($mixcutSynth.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object {
    @{ id = $_.VoiceInfo.Name; culture = $_.VoiceInfo.Culture.Name; gender = $_.VoiceInfo.Gender.ToString() }
  })
  if ($mixcutRequest.action -eq 'voices') {
    ConvertTo-Json -InputObject $mixcutVoices -Compress
  } elseif ($mixcutRequest.action -eq 'synthesize') {
    if (-not ($mixcutVoices | Where-Object { $_.id -eq $mixcutRequest.voice })) { throw 'Selected voice is not installed.' }
    $mixcutSynth.SelectVoice([string]$mixcutRequest.voice)
    $mixcutSynth.Rate = [int]$mixcutRequest.rate
    $mixcutSynth.Volume = 100
    $mixcutFormat = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(24000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
    foreach ($mixcutSegment in $mixcutRequest.segments) {
      $mixcutSynth.SetOutputToWaveFile([string]$mixcutSegment.path, $mixcutFormat)
      $mixcutSynth.Speak([string]$mixcutSegment.text)
      $mixcutSynth.SetOutputToNull()
    }
    @{ ok = $true } | ConvertTo-Json -Compress
  } else { throw 'Unsupported speech operation.' }
} finally { $mixcutSynth.Dispose() }
