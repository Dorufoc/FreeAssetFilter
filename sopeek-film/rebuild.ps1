# Run from Windows PowerShell: powershell -ExecutionPolicy Bypass -File sopeek-film/rebuild.ps1
param([int]$Workers = 5, [switch]$Preview)
$ErrorActionPreference = "Stop"
$scriptDir = Join-Path $env:USERPROFILE ".codex/skills/motion-showreel/scripts"
$projectDir = Split-Path -Parent $PSScriptRoot
$filmPath = "sopeek-film/out/Sopeek-60s-Fluent-Final.mp4"
function Invoke-CheckedNode {
    & node @args
    if ($LASTEXITCODE -ne 0) { throw "node exit $LASTEXITCODE" }
}
Push-Location -LiteralPath $projectDir
try {
    if ($Preview) {
        Invoke-CheckedNode "$scriptDir/editor.mjs" sopeek-film --size 1920x1080 --fps 60 --audio audio/final.wav
        return
    }
    # A player may still have a lock on the previous MP4.
    if (Test-Path -LiteralPath $filmPath) {
        $stamp = Get-Date -Format 'yyyyMMdd-HHmmssfff'
        $filmPath = $filmPath -replace '\.mp4$', "-$stamp.mp4"
    }
    $renderer = Join-Path $scriptDir "render.mjs"
    $spec = @('sopeek-film', '--size', '1920x1080', '--fps', '60')
    Invoke-CheckedNode $renderer @spec --determinism
    Invoke-CheckedNode $renderer @spec --text-check --out sopeek-film/qa/fluentText
    Invoke-CheckedNode $renderer @spec --workers $Workers --crf 15 --audio sopeek-film/audio/final.wav --out $filmPath
    Invoke-CheckedNode $renderer @spec --poster 1.75 --out sopeek-film/out/Sopeek-Fluent.png
    Invoke-CheckedNode $renderer @spec --poster 36.35 --out sopeek-film/out/Sopeek-Fluent-Modes.png
    Invoke-CheckedNode sopeek-film/qa/inspect-local.mjs qa $filmPath --out sopeek-film/qa/fluent --expect-size 1920x1080 --expect-fps 60 --expect-duration 60 --audio required --timeline sopeek-film/timeline.js
} finally {
    Pop-Location
}

