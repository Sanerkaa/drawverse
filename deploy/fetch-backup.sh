#!/usr/bin/env bash
# Свежая копия базы — с бокса к себе на компьютер.
#
#   bash deploy/fetch-backup.sh              # в текущий каталог
#   bash deploy/fetch-backup.sh drawverse D:/копии-drawverse
#
# Нужна, когда хранилища в облаке нет. Копии на боксе снимаются каждую ночь,
# но лежат они рядом с тем, что копируют: пропадёт бокс — пропадут и они.
# Эта команда уносит последнюю оттуда, и дальше копия живёт отдельно от бокса.
#
# Работает поверх той же ssh-записи, которой ты пользуешься для выкладки.
set -euo pipefail

HOST=${1:-drawverse}
INTO=${2:-.}
BACKUPS=/srv/draw-together/backups

mkdir -p "$INTO"

echo "==> Ищу свежую копию на боксе"
# -t сортирует по времени правки, так что первая строка — самая свежая.
# Не дозвонились — это не «копий нет»: беды разные и лечатся по-разному.
# Различить их можно по коду возврата: при пустом списке падает ls, а код
# берётся от head, и он доволен.
if ! NAME=$(ssh "$HOST" "ls -t $BACKUPS/db-* 2>/dev/null | head -1"); then
    echo "Не получилось зайти на бокс «$HOST». Проверь, открывается ли ssh $HOST."
    exit 1
fi
if [ -z "$NAME" ]; then
    echo "На боксе нет ни одной копии. Снять её прямо сейчас:"
    echo "  ssh $HOST 'cd /srv/draw-together && sudo -u draw .venv/bin/python manage.py backup'"
    exit 1
fi
echo "Нашлась: $NAME"

echo "==> Забираю"
scp "$HOST:$NAME" "$INTO/"

HERE="$INTO/$(basename "$NAME")"
# Оборванный перенос оставляет файл на месте, только короче. Молчать об этом
# нельзя: копия, которая не разворачивается, хуже, чем её отсутствие, — на неё
# рассчитывают.
THERE=$(ssh "$HOST" "stat -c%s '$NAME'")
MINE=$(wc -c < "$HERE" | tr -d ' ')
if [ "$THERE" != "$MINE" ]; then
    echo "!! Доехало не целиком: на боксе $THERE байт, здесь $MINE. Повтори."
    exit 1
fi

echo
echo "Готово: $HERE ($MINE байт)"
echo "Разворачивается на боксе так:"
echo "  ssh $HOST 'sudo -u postgres pg_restore --clean --if-exists --no-owner -d drawverse ПУТЬ-К-КОПИИ'"
