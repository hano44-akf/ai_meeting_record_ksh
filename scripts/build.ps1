$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $root
try {
    $python = Join-Path $root '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) { throw 'Run scripts\setup.ps1 first.' }
    & $python -m PyInstaller --noconfirm --onedir --windowed --name AI-Meeting-Recorder --copy-metadata PySide6-Essentials --copy-metadata PyAudioWPatch --copy-metadata faster-whisper --copy-metadata ctranslate2 --collect-data faster_whisper --collect-binaries ctranslate2 main.py
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
    $app = Join-Path $root 'dist\AI-Meeting-Recorder'
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Diagnose.cmd') -Destination $app -Force
    foreach ($name in @('README.md','THIRD_PARTY_NOTICES','LICENSE')) {
        $file = Join-Path $root $name
        if (Test-Path -LiteralPath $file) { Copy-Item -LiteralPath $file -Destination $app -Force }
    }
    Get-ChildItem -LiteralPath '.venv\Lib\site-packages' -Directory -Filter '*.dist-info' | ForEach-Object {
        $licenseDir = Join-Path $_.FullName 'licenses'
        $metadata = $_
        $target = Join-Path $app ('licenses\' + $_.Name)
        if (Test-Path -LiteralPath $licenseDir) {
            New-Item -ItemType Directory -Path $target -Force | Out-Null
            Copy-Item -LiteralPath $licenseDir -Destination $target -Recurse -Force
        }
        Get-ChildItem -LiteralPath $metadata.FullName -File | Where-Object { $_.Name -match '^(LICENSE|COPYING|NOTICE)' } | ForEach-Object {
            New-Item -ItemType Directory -Path $target -Force | Out-Null
            Copy-Item -LiteralPath $_.FullName -Destination $target -Force
        }
    }
} finally { Pop-Location }
