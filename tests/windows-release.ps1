param([string]$Python = 'python', [switch]$TestStartMenu, [string]$ObsArchive, [switch]$SpareHotkeys)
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
& $Python (Join-Path $repo 'tests\setup_layout.py')
Check-Native 'Setup and recovery layout'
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
if ($ObsArchive) { $options += @('--obs-archive', (Resolve-Path -LiteralPath $ObsArchive).Path) }
& $Python -I (Join-Path $bundle 'setup_callcapture.py') install --yes --home $appHome @options
Check-Native 'Fresh packaged installation'
& $Python (Join-Path $repo 'tests\installed_size.py') $appHome
Check-Native 'Installed size and filesystem compression'
if ($TestStartMenu) {
    $shortcutPath = Join-Path ([Environment]::GetFolderPath('Programs')) 'CallCapture for Windows.lnk'
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcutPath)
    if (!(Test-Path -LiteralPath $shortcutPath) -or $shortcut.TargetPath -ne (Join-Path $appHome 'venv\Scripts\pythonw.exe')) {
        throw 'Start menu shortcut is missing or points outside this install'
    }
    $expectedIcon = Join-Path $appHome 'app\CallCapture.ico'
    if (!(Test-Path -LiteralPath $expectedIcon) -or $shortcut.IconLocation -ne "$expectedIcon,0") {
        throw "Start menu shortcut has the wrong icon: $($shortcut.IconLocation)"
    }
    $folder = (New-Object -ComObject Shell.Application).NameSpace([Environment]::GetFolderPath('Programs'))
    $link = $folder.ParseName([IO.Path]::GetFileName($shortcutPath))
    if ($link.ExtendedProperty('System.AppUserModel.ID') -ne 'CallCapture.Windows.Recorder') {
        throw 'Start menu shortcut is missing the recorder taskbar identity'
    }
}
$installedPython = Join-Path $appHome 'venv\Scripts\python.exe'
& $installedPython -I -m pip check
Check-Native 'Installed dependencies'
& $Python -I (Join-Path $repo 'tests\upgrades.py') $bundle $appHome
Check-Native 'Packaged update, rollback, settings and archive preservation'
& $installedPython (Join-Path $repo 'tests\ui_controller.py')
Check-Native 'Controller, receipt and source health regressions'
& $installedPython (Join-Path $repo 'tests\archive_review.py')
Check-Native 'Interrupted call review and failed transcript reconciliation'
& $installedPython (Join-Path $repo 'tests\library_checks.py')
Check-Native 'Call history, transcript search and playback'
& $installedPython (Join-Path $repo 'tests\preferences.py')
Check-Native 'Isolated sign-in links and shortcut changes'
& $installedPython (Join-Path $repo 'tests\speech_checks.py')
Check-Native 'Local model selection and transcription options'
& $installedPython (Join-Path $repo 'tests\storage_checks.py') $appHome
Check-Native 'Storage dashboard and guarded recycling'
& $installedPython (Join-Path $repo 'tests\ui_layout.py')
Check-Native 'Panel layout, selectors and sound check controls'
$keyOptions = @()
if ($SpareHotkeys) { $keyOptions += '--spare-hotkeys' }
& $installedPython (Join-Path $repo 'tests\package_e2e.py') --home $appHome --scratch $session @keyOptions
Check-Native 'Packaged end-to-end synthetic calls'
$archiveRoot = Join-Path $session 'archive'
$savedCalls = @(Get-ChildItem -LiteralPath $archiveRoot -Recurse -File -Filter '*.mkv')
$transcripts = @(Get-ChildItem -LiteralPath $archiveRoot -Recurse -File -Filter '*.txt')
if ($savedCalls.Count -ne 4 -or $transcripts.Count -ne 4) {
    throw 'Expected four saved calls and transcripts after sound check and discard'
}
$before = @($savedCalls + $transcripts | Get-FileHash)
& $Python -I (Join-Path $appHome 'setup_callcapture.py') remove --yes --home $appHome
Check-Native 'Uninstall'
if (Test-Path -LiteralPath $appHome) { throw 'Installation directory still present after removal' }
if ($TestStartMenu -and (Test-Path -LiteralPath $shortcutPath)) { throw 'Owned Start menu shortcut survived removal' }
foreach ($recording in $before) {
    if ((Get-FileHash -LiteralPath $recording.Path).Hash -ne $recording.Hash) { throw 'Uninstall changed a saved call or transcript' }
}
Write-Host "Passed the Windows package lifecycle. Tested archive SHA-256: $expected"
