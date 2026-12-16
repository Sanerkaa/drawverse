# Свежая копия базы — с бокса к себе на компьютер. Для PowerShell: ssh и scp
# в Windows свои, ставить ничего не нужно.
#
#   powershell -ExecutionPolicy Bypass -File deployetch-backup.ps1 -Into D:\копии-drawverse
#
# Копии на боксе снимаются каждую ночь, но лежат рядом с тем, что копируют:
# пропадёт бокс — пропадут и они. Эта команда уносит последнюю оттуда.
param(
    # $Host в PowerShell занят под своё, поэтому бокс зовётся здесь Box.
    [string]$Box  = 'drawverse',
    [string]$Into = '.'
)

$ErrorActionPreference = 'Stop'
$Backups = '/srv/draw-together/backups'

New-Item -ItemType Directory -Force -Path $Into | Out-Null

Write-Output '==> Ищу свежую копию на боксе'
# -t сортирует по времени правки: первая строка — самая свежая.
$name = (ssh $Box "ls -t $Backups/db-* 2>/dev/null | head -1")
# Не дозвонились — это не «копий нет»: беды разные и лечатся по-разному.
# Различить их можно по коду возврата: при пустом списке падает ls, а код
# берётся от head, и он доволен.
if ($LASTEXITCODE -ne 0) {
    Write-Output "Не получилось зайти на бокс «$Box». Проверь, открывается ли `ssh $Box`."
    exit 1
}
if ($name) { $name = $name.Trim() }
if (-not $name) {
    Write-Output 'На боксе нет ни одной копии. Снять её прямо сейчас:'
    Write-Output "  ssh $Box 'cd /srv/draw-together && sudo -u draw .venv/bin/python manage.py backup'"
    exit 1
}
Write-Output "Нашлась: $name"

Write-Output '==> Забираю'
scp "${Box}:$name" $Into
if ($LASTEXITCODE -ne 0) { Write-Output 'scp не справился. Повтори.'; exit 1 }

$here = Join-Path $Into (Split-Path $name -Leaf)
# Оборванный перенос оставляет файл на месте, только короче. Молчать об этом
# нельзя: копия, которая не развернётся, хуже, чем её отсутствие — на неё
# ведь рассчитывают.
$there = [int64]((ssh $Box "stat -c%s '$name'").Trim())
$mine = (Get-Item $here).Length
if ($there -ne $mine) {
    Write-Output "!! Доехало не целиком: на боксе $there байт, здесь $mine. Повтори."
    exit 1
}

Write-Output ''
Write-Output "Готово: $here ($mine байт)"
Write-Output 'Разворачивается на боксе так:'
Write-Output "  ssh $Box 'sudo -u postgres pg_restore --clean --if-exists --no-owner -d drawverse ПУТЬ-К-КОПИИ'"
