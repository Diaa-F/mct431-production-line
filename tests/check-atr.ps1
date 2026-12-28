$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
Push-Location $root
try {
    New-Item -ItemType Directory -Force .local/atr-c | Out-Null
    if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) {
        $vs = Get-ChildItem 'C:/Program Files/Microsoft Visual Studio/2022/*/Common7/Tools/Launch-VsDevShell.ps1' | Select-Object -First 1
        & $vs.FullName -SkipAutomaticLocation -Arch amd64 -HostArch amd64
    }
    cl.exe /nologo /std:c11 /W4 /WX /LD /I firmware/esp32_a_production/main /Fo.local/atr-c/ firmware/common/atr.c firmware/esp32_a_production/main/crc16.c /link /OUT:.local/atr-c/atr.dll /IMPLIB:.local/atr-c/atr.lib /EXPORT:atr_encode /EXPORT:atr_validate
    if ($LASTEXITCODE) { throw 'C build failed' }
    .local/bench/Scripts/python.exe -B tests/atr_interop.py
    if ($LASTEXITCODE) { throw 'Interop test failed' }
} finally {
    Pop-Location
}

