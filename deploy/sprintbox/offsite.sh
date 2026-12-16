#!/usr/bin/env bash
# Включить отправку копий базы в хранилище. Запускать от root:
#
#   bash /srv/draw-together/deploy/sprintbox/offsite.sh \
#       https://storage.yandexcloud.net имя-корзины ru-central1 идентификатор секрет
#
# Ключи сперва проверяются пробной отправкой и только потом попадают в .env:
# половина настроек в файле хуже, чем их отсутствие — ежедневная копия будет
# каждую ночь пытаться уехать и каждую ночь не уезжать, и заметить это будет
# негде.
set -euo pipefail

APP=/srv/draw-together
ENV="$APP/.env"

if [ $# -ne 5 ]; then
    echo "Нужно пять значений: endpoint bucket region key secret"
    echo "Например: bash $0 https://storage.yandexcloud.net drawverse-copies ru-central1 ИДЕНТИФИКАТОР СЕКРЕТ"
    exit 1
fi
ENDPOINT=$1; BUCKET=$2; REGION=$3; KEY=$4; SECRET=$5

[ -f "$ENV" ] || { echo "нет $ENV — сначала разверни сайт через bootstrap.sh"; exit 1; }
if grep -q '^BACKUP_KEY=' "$ENV"; then
    echo "BACKUP_KEY в .env уже есть: хранилище настроено. Сначала убери прежние строки BACKUP_*."
    exit 0
fi

echo "==> Пробная отправка"
# Окружение важнее .env — проект читает файл только для того, чего в окружении
# нет. Поэтому проверить ключи можно, ничего ещё не записав.
sudo -u draw env \
    BACKUP_ENDPOINT="$ENDPOINT" BACKUP_BUCKET="$BUCKET" BACKUP_REGION="$REGION" \
    BACKUP_KEY="$KEY" BACKUP_SECRET="$SECRET" \
    "$APP/.venv/bin/python" "$APP/manage.py" offsitecheck

echo "==> Записываем в .env"
# Дописываем в конец: если файл кончается без перевода строки, первая строка
# приклеится к последней, и сайт после такого не поднимется.
if [ -s "$ENV" ] && [ -n "$(tail -c1 "$ENV")" ]; then
    echo >> "$ENV"
fi
{
    printf 'BACKUP_ENDPOINT=%s\n' "$ENDPOINT"
    printf 'BACKUP_BUCKET=%s\n' "$BUCKET"
    printf 'BACKUP_REGION=%s\n' "$REGION"
    printf 'BACKUP_KEY=%s\n' "$KEY"
    printf 'BACKUP_SECRET=%s\n' "$SECRET"
} >> "$ENV"
chown draw:draw "$ENV"
chmod 600 "$ENV"

echo "==> Снимаем копию прямо сейчас"
sudo -u draw "$APP/.venv/bin/python" "$APP/manage.py" backup

cat <<DONE

Готово. Копия уехала, и дальше она будет уезжать каждую ночь в 03:00.

Проверить, что всё ещё уезжает:
  sudo -u draw $APP/.venv/bin/python $APP/manage.py offsitecheck

Срок жизни копий задаёт правило самого хранилища, а не бокс: ключам бокса
хватает права только класть, и взломанный бокс не сотрёт то, что уже уехало.
DONE
