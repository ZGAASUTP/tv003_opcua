# Сборка двух комплектов: Program (OPC UA-сервер) и Emulator (эмулятор весов).
#
#   powershell -ExecutionPolicy Bypass -File build\build.ps1
#
# Program\  — Vesy.exe, Runtime, app, Docs (руководства), config.json, SourceCode
# Emulator\ — VesyEmulator.exe, Runtime, app, docs, README, SourceCode
#
# Скрипт лежит в Program\SourceCode\build; исходники Program — в Program\SourceCode,
# исходники эмулятора — в Emulator\SourceCode. Оба каталога SourceCode не изменяются.

param(
    [string]$Python = 'D:\DSH\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python'
)

$ErrorActionPreference = 'Stop'
$source = Split-Path -Parent $PSScriptRoot          # Program\SourceCode
$program = Split-Path -Parent $source               # Program
$root = Split-Path -Parent $program                 # корень репозитория
$emulator = Join-Path $root 'Emulator'
$emulatorSource = Join-Path $emulator 'SourceCode'
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { $csc = 'C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe' }
if (-not (Test-Path $csc)) { throw 'Не найден компилятор C# (csc.exe) из .NET Framework 4.x' }
if (-not (Test-Path (Join-Path $Python 'python.exe'))) { throw "Не найден Python: $Python" }

Write-Host "Исходники : $source"
Write-Host "Program   : $program"
Write-Host "Emulator  : $emulator"

# --- очистка предыдущей сборки (SourceCode, Docs и сертификаты сохраняются) --
foreach ($item in @('Runtime', 'app', 'Vesy.exe', 'config.json')) {
    $path = Join-Path $program $item
    if (Test-Path $path) { Remove-Item $path -Recurse -Force }
}
foreach ($item in @('Runtime', 'app', 'docs', 'README.md', 'VesyEmulator.exe')) {
    $path = Join-Path $emulator $item
    if (Test-Path $path) { Remove-Item $path -Recurse -Force }
}
New-Item -ItemType Directory -Force -Path (Join-Path $program 'logs'), (Join-Path $program 'Docs') | Out-Null

# --- 1. Запускатель -------------------------------------------------------
Write-Host 'Компилирую Vesy.exe...'
& $csc /nologo /target:winexe /platform:anycpu /optimize+ /out:"$program\Vesy.exe" (Join-Path $PSScriptRoot 'launcher.cs')
if ($LASTEXITCODE -ne 0) { throw "csc завершился с кодом $LASTEXITCODE" }
Copy-Item (Join-Path $program 'Vesy.exe') (Join-Path $emulator 'VesyEmulator.exe')

# --- 2. Переносимый Python ------------------------------------------------
$commonDrop = @('numpy', 'numpy.libs', 'pandas', 'pandas.libs', 'PIL', 'pillow-12.3.0.dist-info',
                'docx', 'python_docx-1.2.0.dist-info', 'pptx', 'python_pptx-1.0.2.dist-info',
                'openpyxl', 'openpyxl-3.1.5.dist-info', 'lxml', 'xlsxwriter', 'xlsxwriter-3.2.9.data',
                'xlsxwriter-3.2.9.dist-info', 'et_xmlfile', 'et_xmlfile-2.0.0.dist-info',
                'pip', 'pip-26.2.1.dist-info')

function Copy-Runtime([string]$target, [string[]]$extraDrop) {
    Write-Host "Копирую Runtime -> $target"
    robocopy $Python $target /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ include libs Scripts /XF '*.pyc' | Out-Null
    foreach ($name in ($commonDrop + $extraDrop)) {
        $path = Join-Path $target "Lib\site-packages\$name"
        if (Test-Path $path) { Remove-Item $path -Recurse -Force }
    }
    Get-ChildItem $target -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
}

# --- 3. Program -----------------------------------------------------------
Copy-Runtime (Join-Path $program 'Runtime') @()
robocopy (Join-Path $source 'app') (Join-Path $program 'app') /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ /XF '*.pyc' | Out-Null
Copy-Item (Join-Path $source 'config.json') (Join-Path $program 'config.json')

# --- 4. Emulator ----------------------------------------------------------
$opcDrop = @('asyncua', 'asyncua-2.1.0.dist-info', 'aiosqlite', 'aiosqlite-0.22.1.dist-info',
             'anyio', 'anyio-4.16.0.dist-info', 'cryptography', 'cryptography-50.0.2.dist-info',
             'cffi', 'cffi-2.1.1.dist-info', 'pycparser', 'pycparser-3.12.dist-info',
             'dateutil', 'python_dateutil-2.9.0.post0.dist-info', 'pytz', 'pytz-2026.6.dist-info',
             'sortedcontainers', 'sortedcontainers-2.4.0.dist-info',
             'typing_extensions-4.16.0.dist-info', 'six-1.17.0.dist-info',
             'idna', 'idna-3.20.dist-info', 'tzdata', 'tzdata-2025.2.dist-info')
Copy-Runtime (Join-Path $emulator 'Runtime') $opcDrop

$emuApp = Join-Path $emulator 'app'
New-Item -ItemType Directory -Path $emuApp | Out-Null
robocopy (Join-Path $emulatorSource 'app') $emuApp /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ /XF '*.pyc' | Out-Null

New-Item -ItemType Directory -Force -Path (Join-Path $emulator 'docs') | Out-Null
Copy-Item (Join-Path $emulatorSource 'README.md') (Join-Path $emulator 'README.md')
robocopy (Join-Path $emulatorSource 'docs') (Join-Path $emulator 'docs') /E /NFL /NDL /NJH /NJS /NP | Out-Null

# --- 5. Снятие метки интернета (иначе SmartScreen блокирует запуск) -------
foreach ($exe in @((Join-Path $program 'Vesy.exe'), (Join-Path $emulator 'VesyEmulator.exe'))) {
    try { Unblock-File -Path $exe -ErrorAction SilentlyContinue } catch { }
}

# --- 6. Итог --------------------------------------------------------------
$programMb = [math]::Round(((Get-ChildItem (Join-Path $program 'Runtime') -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
$emulatorMb = [math]::Round(((Get-ChildItem (Join-Path $emulator 'Runtime') -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
Write-Host ''
Write-Host 'Готово.'
Write-Host "  Program\Vesy.exe           — монитор + OPC UA (Runtime $programMb МБ)"
Write-Host "  Emulator\VesyEmulator.exe  — эмулятор терминала (Runtime $emulatorMb МБ)"
