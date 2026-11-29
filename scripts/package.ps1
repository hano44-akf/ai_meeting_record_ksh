$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $root
try {
    if (!(Test-Path -LiteralPath 'dist\AI-Meeting-Recorder\AI-Meeting-Recorder.exe')) { throw 'Run scripts\build.ps1 first.' }
    foreach ($extra in @('models','runtime')) {
        if (Test-Path -LiteralPath (Join-Path 'dist\AI-Meeting-Recorder' $extra)) {
            throw 'Run scripts\build.ps1 before packaging to exclude local models and GPU libraries.'
        }
    }
    Copy-Item -LiteralPath 'scripts\Install.cmd' -Destination 'dist\Install.cmd' -Force
    Compress-Archive -Path 'dist\AI-Meeting-Recorder','dist\Install.cmd' -DestinationPath 'dist\AI-Meeting-Recorder-0.1.3-win-x64.zip' -CompressionLevel Optimal -Force
    Get-FileHash -LiteralPath 'dist\AI-Meeting-Recorder-0.1.3-win-x64.zip' -Algorithm SHA256
} finally { Pop-Location }
