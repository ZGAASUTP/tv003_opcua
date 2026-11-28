# Снимает с файлов метку интернета (Mark-of-the-Web), из-за которой Windows
# показывает «Система Windows защитила ваш компьютер» (SmartScreen).
#
#   powershell -ExecutionPolicy Bypass -File unblock.ps1
#   powershell -ExecutionPolicy Bypass -File unblock.ps1 -Path "D:\Vesy"
#
# Скрипт без параметров обрабатывает каталог Program (рядом с SourceCode).

param(
    [string]$Path = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
)

if (-not (Test-Path $Path)) { throw "Не найден каталог: $Path" }
$count = 0
Get-ChildItem -Path $Path -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
    try {
        Unblock-File -Path $_.FullName -ErrorAction Stop
        $count++
    }
    catch { }
}
Write-Host "Метка интернета снята: $Path (обработано файлов: $count)"
