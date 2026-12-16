#!/usr/bin/env bash
# Разворачивает Draw Verse на чистом Debian 13. Запускать от root:
#   bash bootstrap.sh <домен-или-IP>[,ещё-имя,...]
# Повторный запуск безопасен: обновляет код и перезапускает сервис.

set -euo pipefail

HOST="${1:?укажи домен или IP, на котором будет работать сайт}"
# Django ждёт имена через запятую, nginx — через пробел.
NGINX_HOST="${HOST//,/ }"
APP=/srv/draw-together
# Репозиторий закрытый, поэтому по SSH с деплой-ключом бокса.
REPO="${2:-git@github.com:Sanerkaa/draw-together.git}"

echo "==> Пакеты"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv python3-pip git nginx certbot python3-certbot-nginx >/dev/null

echo "==> Файл подкачки"
# Памяти на тарифе всего 0,6 ГБ: без подкачки сборка зависимостей упирается в предел.
if [ ! -f /swapfile ]; then
    fallocate -l 1G /swapfile
    chmod 600 /swapfile
    mkswap -q /swapfile
    swapon /swapfile
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "==> Код"
id draw >/dev/null 2>&1 || adduser --system --group --home "$APP" draw >/dev/null
# Каталог принадлежит draw, а git работает от root — иначе он считает это подозрительным.
git config --global --add safe.directory "$APP" 2>/dev/null || true
# Связь с GitHub иногда обрывается на ровном месте, поэтому пробуем несколько раз.
pull() { [ -d "$APP/.git" ] && git -C "$APP" pull --ff-only || git clone --quiet "$REPO" "$APP"; }
for attempt in 1 2 3; do
    if pull; then break; fi
    [ "$attempt" = 3 ] && { echo "GitHub не отвечает, код не обновлён"; exit 1; }
    echo "    попытка $attempt не удалась, ждём 5 секунд"
    sleep 5
done

echo "==> Окружение Python"
[ -d "$APP/.venv" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install --quiet --upgrade pip wheel
"$APP/.venv/bin/pip" install --quiet -r "$APP/requirements.txt"

echo "==> Настройки"
if [ ! -f "$APP/.env" ]; then
    SECRET=$("$APP/.venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(48))')
    cat > "$APP/.env" <<EOF
DJANGO_DEBUG=0
DJANGO_SECRET_KEY=$SECRET
DJANGO_ALLOWED_HOSTS=$HOST
DJANGO_HTTPS=0
EOF
fi
chown -R draw:draw "$APP"
chmod 600 "$APP/.env"

echo "==> Слой сообщений"
# Подписки живого канала переезжают из памяти процесса в Redis: только так их
# видит не один процесс, а все. Debian ставит его слушающим localhost — наружу
# выставлять нечего, обращается к нему лишь само приложение.
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq redis-server >/dev/null
systemctl enable --quiet --now redis-server
grep -q '^REDIS_URL=' "$APP/.env" || echo 'REDIS_URL=redis://127.0.0.1:6379/0' >> "$APP/.env"
# Рабочих процессов у сайта. Пока база в файле SQLite, он ровно один: два
# процесса дрались бы за право писать. Второго добавляет postgres.sh, когда
# база переедет, — и сайт проверяет это сам, так что порядок не перепутать.
grep -q '^WEB_WORKERS=' "$APP/.env" || echo 'WEB_WORKERS=1' >> "$APP/.env"

echo "==> База и статика"
# .env manage.py читает сам, подставлять переменные шеллом не нужно.
sudo -u draw "$APP/.venv/bin/python" "$APP/manage.py" migrate --noinput
sudo -u draw "$APP/.venv/bin/python" "$APP/manage.py" collectstatic --noinput --clear >/dev/null

echo "==> Сервис"
install -m 644 "$APP/deploy/sprintbox/draw-together.service" /etc/systemd/system/draw-together.service
systemctl daemon-reload
systemctl enable --quiet draw-together
systemctl restart draw-together

echo "==> Веб-сервер"
SITE=/etc/nginx/sites-available/draw-together
# После выпуска сертификата конфиг правит certbot: перезаписав его, мы бы выключили HTTPS.
if [ -f "$SITE" ] && grep -q ssl_certificate "$SITE"; then
    echo "    конфиг трогать не будем: в нём уже прописан сертификат"
    # Целиком не перезаписываем, но недостающий блок живого канала дописываем:
    # без него WebSocket не проходит, а сам блок появился позже сертификата.
    bash "$APP/deploy/sprintbox/add-ws-location.sh" "$SITE" || true
else
    sed "s/__HOST__/$NGINX_HOST/g" "$APP/deploy/sprintbox/nginx-site.conf" > "$SITE"
fi
ln -sf "$SITE" /etc/nginx/sites-enabled/draw-together
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

echo "==> Резервные копии базы"
# Копия снимается средствами самой SQLite: при журнале WAL обычное копирование
# файла даёт вчерашнюю или битую копию. Лежат копии здесь же, на боксе, —
# от испорченной миграции это спасает, от потери бокса нет.
install -d -o draw -g draw -m 750 "$APP/backups"
install -m 644 "$APP/deploy/sprintbox/draw-backup.service" /etc/systemd/system/draw-backup.service
install -m 644 "$APP/deploy/sprintbox/draw-backup.timer" /etc/systemd/system/draw-backup.timer

echo "==> Уборка старых комнат"
# Раньше это было заданием cron — и молча не работало: в образе Debian для
# бокса cron не установлен, а файл в /etc/cron.d без него просто лежит. Systemd
# здесь есть заведомо, им и заводим: таймер видно в systemctl list-timers, а
# что вышло в последний раз — в journalctl.
install -m 644 "$APP/deploy/sprintbox/draw-purge.service" /etc/systemd/system/draw-purge.service
install -m 644 "$APP/deploy/sprintbox/draw-purge.timer" /etc/systemd/system/draw-purge.timer
systemctl daemon-reload
systemctl enable --quiet --now draw-purge.timer draw-backup.timer
rm -f /etc/cron.d/draw-together

# Копия, лежащая рядом с тем, что она копирует, не переживёт потери бокса.
# Ежедневная команда говорит об этом каждую ночь — но говорит в журнал, куда
# никто не смотрит. Поэтому то же самое здесь, где на вывод действительно
# глядят: на каждой выкладке, пока не настроено.
if ! grep -q '^BACKUP_KEY=' "$APP/.env" 2>/dev/null; then
    echo
    echo "!! Копии базы никуда не уезжают: лежат здесь же, на боксе."
    echo "   Потерю бокса они не переживут. Включить отправку наружу:"
    echo "   bash $APP/deploy/sprintbox/offsite.sh <endpoint> <корзина> <зона> <ключ> <секрет>"
    echo
fi

echo "==> Готово: http://$HOST/"
