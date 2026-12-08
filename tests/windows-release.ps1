param([string]$Python = 'python', [switch]$TestStartMenu)
$ErrorActionPreference = 'Stop'
function Check-Native([string]$Operation) {
    if ($LASTEXITCODE -ne 0) { throw "$Operation failed ($LASTEXITCODE)" }
}
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$scratch = Join-Path ([IO.Path]::GetTempPath()) ('callcapture-packaged-' + [guid]::NewGuid())
$appHome = Join-Path $scratch 'installed app'
$unpacked = Join-Path $scratch 'unpacked'
$session = Join-Path $scratch 'session'
New-Item -ItemType Directory -Path $scratch | Out-Null
Write-Host "Temporary test folder: $scratch"
$buildOutput = @(& $Python (Join-Path $repo 'build.py'))
Check-Native 'Release build'
$buildOutput | Write-Host
$buildResult = [regex]::Match([string]($buildOutput | Select-Object -Last 1), '^(?<digest>[0-9a-fA-F]{64}) +(?<archive>\S.*[.]zip)$')
if (!$buildResult.Success) { throw 'Release build did not report its archive and SHA-256' }
$archive = $buildResult.Groups['archive'].Value
$reportedDigest = $buildResult.Groups['digest'].Value
$expected = (Get-Content -LiteralPath "$archive.sha256" -Raw).Split(' ')[0]
if ($expected -ne $reportedDigest -or (Get-FileHash -LiteralPath $archive).Hash -ne $expected) { throw 'Archive digest mismatch' }
Expand-Archive -LiteralPath $archive -DestinationPath $unpacked
$bundle = Join-Path $unpacked ([IO.Path]::GetFileNameWithoutExtension($archive))
$options = @()
if ($TestStartMenu) { $options += '--shortcut' }
& $Python -I (Join-Path $bundle 'setup_callcapture.py') install --yes --home $appHome @options
Check-Native 'Fresh packaged installation'
if ($TestStartMenu) {
    $shortcutPath = Join-Path ([Environment]::GetFolderPath('Programs')) 'CallCapture for Windows.lnk'
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcutPath)
    if (!(Test-Path -LiteralPath $shortcutPath) -or $shortcut.TargetPath -ne (Join-Path $appHome 'venv\Scripts\pythonw.exe')) {
        throw 'Start menu shortcut is missing or points outside this install'
    }
}
$installedPython = Join-Path $appHome 'venv\Scripts\python.exe'
& $installedPython -I -m pip check
Check-Native 'Installed dependencies'
& $installedPython (Join-Path $repo 'tests\package_e2e.py') --home $appHome --scratch $session
Check-Native 'Packaged end-to-end synthetic calls'
$before = @(Get-ChildItem -LiteralPath $session -Recurse -File -Filter '*.mkv' | Get-FileHash)
if ($before.Count -lt 2) { throw 'Two recovered/saved audio outputs are required' }
& $Python -I (Join-Path $appHome 'setup_callcapture.py') remove --yes --home $appHome
Check-Native 'Uninstall'
if (Test-Path -LiteralPath $appHome) { throw 'Installation directory still present after removal' }
if ($TestStartMenu -and (Test-Path -LiteralPath $shortcutPath)) { throw 'Owned Start menu shortcut survived removal' }
foreach ($recording in $before) {
    if ((Get-FileHash -LiteralPath $recording.Path).Hash -ne $recording.Hash) { throw 'Uninstall changed saved audio' }
}
Write-Host "Passed the Windows package lifecycle. Tested archive SHA-256: $expected"
