#!/usr/bin/env bash
# Дописывает в живой конфиг nginx блок для живого канала комнаты.
#
# Обычно конфиг кладёт bootstrap.sh из шаблона, но после выпуска сертификата
# файл правит certbot — перезаписать его значит выключить HTTPS. Поэтому
# недостающий блок дописывается на месте. Повторный запуск ничего не делает.
set -euo pipefail

SITE=${1:-/etc/nginx/sites-available/draw-together}
[ -f "$SITE" ] || { echo "нет файла $SITE"; exit 1; }

if grep -q 'location /ws/' "$SITE"; then
    echo "блок /ws/ уже на месте"
    exit 0
fi

BACKUP="$SITE.before-ws"
cp "$SITE" "$BACKUP"

python3 - "$SITE" <<'PY'
import io, sys

path = sys.argv[1]
text = io.open(path, encoding='utf-8').read()
block = """    # Живой канал комнаты. Рукопожатие нужно пропустить как есть, а соединение
    # держится открытым часами — обычного тайм-аута в минуту ему мало.
    location /ws/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 1h;
        proxy_send_timeout 1h;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

"""
anchor = '    location / {\n'
if text.count(anchor) != 1:
    raise SystemExit(f'ожидался ровно один «location / {{», нашлось {text.count(anchor)}')
io.open(path, 'w', encoding='utf-8').write(text.replace(anchor, block + anchor))
PY

# Сломанный конфиг оставлять нельзя: не прошла проверка — возвращаем прежний.
if ! nginx -t; then
    cp "$BACKUP" "$SITE"
    echo "конфиг не прошёл проверку, вернула прежний"
    exit 1
fi
systemctl reload nginx
echo "готово: /ws/ проксируется, прежний конфиг лежит рядом как $BACKUP"
