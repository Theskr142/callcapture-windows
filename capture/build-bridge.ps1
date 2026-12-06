param([string]$Zig = 'zig')
$ErrorActionPreference = 'Stop'
$compiler = (Get-Command -Name $Zig -CommandType Application).Source
$scratch = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('callcapture-build-' + [guid]::NewGuid()))
Push-Location -LiteralPath $scratch.FullName
try {
    $source = Join-Path $PSScriptRoot 'meter_bridge.c'
    & $compiler cc -target x86_64-windows-gnu -std=c11 -O2 -s -shared $source -luser32 -lole32 -o meter_bridge.dll
    if ($LASTEXITCODE -ne 0) { throw 'The Windows capture helper failed to compile.' }
    Copy-Item -LiteralPath '.\meter_bridge.dll' -Destination (Join-Path $PSScriptRoot 'meter_bridge.dll') -Force
} finally {
    Pop-Location
    foreach ($name in @('meter_bridge.dll', 'meter_bridge.lib')) {
        $file = Join-Path $scratch.FullName $name
        if (Test-Path -LiteralPath $file -PathType Leaf) { Remove-Item -LiteralPath $file }
    }
    if (!(Get-ChildItem -LiteralPath $scratch.FullName -Force)) { [IO.Directory]::Delete($scratch.FullName) }
}
