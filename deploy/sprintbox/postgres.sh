#!/usr/bin/env bash
# Переезд базы с SQLite на PostgreSQL. Запускать от root один раз:
#   bash /srv/draw-together/deploy/sprintbox/postgres.sh
#
# Что делает: ставит и настраивает PostgreSQL под тесный бокс, заводит базу и
# пользователя, останавливает сайт, снимает прощальную копию SQLite, переносит
# все строки и запускает сайт обратно. Прежний файл базы остаётся лежать рядом,
# так что откатиться можно, убрав DATABASE_URL из .env.
set -euo pipefail

APP=/srv/draw-together
ENV="$APP/.env"
OLD="$APP/db.sqlite3"
DB=drawverse
ROLE=draw

[ -f "$ENV" ] || { echo "нет $ENV — сначала разверни сайт через bootstrap.sh"; exit 1; }
if grep -q '^DATABASE_URL=' "$ENV"; then
    echo "DATABASE_URL уже задан: похоже, переезд уже был. Ничего не трогаю."
    exit 0
fi
[ -f "$OLD" ] || { echo "нет $OLD — переезжать не из чего"; exit 1; }

echo "==> Пакеты"
export DEBIAN_FRONTEND=noninteractive
# Списки пакетов сперва: без них apt идёт за версиями, которых на зеркале уже
# нет, и install падает на 404. Бокс обновляют редко, случай не редкий.
apt-get update -qq >/dev/null 2>&1 || true
# postgresql-common ставим первым нарочно. На чистой машине скрипт настройки
# самого postgresql зовёт pg_lsclusters, а живёт тот в postgresql-common: в
# одной установке порядок не гарантирован, и apt разом возвращает ошибку, хотя
# пакеты встают целыми. Двумя шагами этого не случается.
apt-get install -y -qq postgresql-common >/dev/null 2>&1 || true
apt-get install -y -qq postgresql postgresql-client >/dev/null 2>&1 || true
# Верим не коду возврата, а тому, что получилось.
for tool in psql createdb pg_dump; do
    command -v "$tool" >/dev/null || { echo "нет $tool — PostgreSQL не установился"; exit 1; }
done

echo "==> Настройки под тесный бокс"
# Памяти на тарифе меньше гигабайта, и делить её приходится с сайтом, Redis и
# nginx. Значения по умолчанию рассчитаны на машину побольше.
CONF=$(ls -d /etc/postgresql/*/main/conf.d 2>/dev/null | head -1)
[ -n "$CONF" ] || { echo "кластер PostgreSQL не создан — дальше идти некуда"; exit 1; }
cat > "$CONF/draw-verse.conf" <<'SETTINGS'
# Draw Verse: бокс на 0,6 ГБ, и база на нём не одна.
shared_buffers = 48MB
effective_cache_size = 128MB
work_mem = 2MB
maintenance_work_mem = 24MB
max_connections = 20
SETTINGS
systemctl enable --quiet --now postgresql
systemctl restart postgresql

echo "==> База и пользователь"
PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
sudo -u postgres psql -v ON_ERROR_STOP=1 -q <<SQL
DO \$\$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$ROLE') THEN
        CREATE ROLE $ROLE LOGIN;
    END IF;
END \$\$;
ALTER ROLE $ROLE WITH PASSWORD '$PASSWORD';
SQL
if ! sudo -u postgres psql -lqt | cut -d'|' -f1 | grep -qw "$DB"; then
    sudo -u postgres createdb -O "$ROLE" "$DB"
fi

# Дальше сайт останавливается, и любая осечка оставила бы его лежать с
# полузаписанным .env. Поэтому с этого места — откат на прежнюю базу.
rollback() {
    echo
    echo "!! Переезд не удался. Возвращаю сайт на прежнюю базу."
    sed -i '/^DATABASE_URL=/d;/^OLD_DATABASE_URL=/d' "$ENV"
    # Рабочий снова один: на базе в файле второй всё равно не запустится.
    if grep -q '^WEB_WORKERS=' "$ENV"; then
        sed -i 's/^WEB_WORKERS=.*/WEB_WORKERS=1/' "$ENV"
    fi
    [ -f "$OLD" ] || [ ! -f "$OLD.before-postgres" ] || mv "$OLD.before-postgres" "$OLD"
    systemctl start draw-together || true
    echo "Сайт снова на SQLite. Что именно не вышло — видно выше."
}
trap rollback ERR

echo "==> Останавливаем сайт: в прежнюю базу больше никто не пишет"
systemctl stop draw-together

echo "==> Прощальная копия прежней базы"
sudo -u draw "$APP/.venv/bin/python" "$APP/manage.py" backup --here --into "$APP/backups"

echo "==> Новые настройки"
# Строки дописываются в конец, и если файл кончается без перевода строки,
# первая из них приклеится к последней. Правят .env руками редко, но одного
# раза хватит: сайт после такого не поднимется, а причина будет неочевидной.
if [ -s "$ENV" ] && [ -n "$(tail -c1 "$ENV")" ]; then
    echo >> "$ENV"
fi
URL="postgres://$ROLE:$PASSWORD@127.0.0.1:5432/$DB"
printf 'DATABASE_URL=%s\n' "$URL" >> "$ENV"
printf 'OLD_DATABASE_URL=sqlite:///%s\n' "$OLD" >> "$ENV"
chown draw:draw "$ENV"
chmod 600 "$ENV"

echo "==> Схема в новой базе"
sudo -u draw "$APP/.venv/bin/python" "$APP/manage.py" migrate --noinput

echo "==> Переносим строки"
sudo -u draw "$APP/.venv/bin/python" "$APP/manage.py" carryover

# Прежняя база нужна была только на время переезда; читать её больше незачем.
sed -i '/^OLD_DATABASE_URL=/d' "$ENV"

# Теперь, когда писать в базу может не один процесс, можно и рабочих побольше.
if grep -q '^WEB_WORKERS=' "$ENV"; then
    sed -i 's/^WEB_WORKERS=.*/WEB_WORKERS=2/' "$ENV"
else
    echo 'WEB_WORKERS=2' >> "$ENV"
fi
mv "$OLD" "$OLD.before-postgres"
rm -f "$OLD-wal" "$OLD-shm"

echo "==> Запускаем сайт"
systemctl start draw-together
systemctl is-active draw-together
# «Запущено» — про процесс, а не про сайт: с недоступной базой он тоже
# поднимется, и узнали бы мы об этом с первой открытой страницы. Поэтому
# спрашиваем сам сайт, а он в этом ответе ходит и в базу.
# PYTHONUTF8: код приезжает Python-у со стандартного ввода, и в голой локали
# он читал бы его не как UTF-8 — на первой же русской строке всё оборвалось бы.
PYTHONUTF8=1 python3 - <<'CHECK'
import sys, time, urllib.request
последняя = None
for _ in range(15):
    try:
        with urllib.request.urlopen('http://127.0.0.1:8000/health/', timeout=3) as ответ:
            if ответ.status == 200:
                print('Сайт отвечает, база на месте.')
                sys.exit(0)
            последняя = f'ответ {ответ.status}'
    except Exception as беда:
        последняя = беда
    time.sleep(1)
print(f'Сайт не отвечает: {последняя}', file=sys.stderr)
sys.exit(1)
CHECK
# Дошли до конца: возвращать больше нечего.
trap - ERR

cat <<DONE

Готово. Сайт работает на PostgreSQL.
Прежняя база лежит рядом как $OLD.before-postgres — не удаляй её, пока не
убедишься, что всё на месте.

Откат: убрать строку DATABASE_URL из $ENV, вернуть файл базы на место
(mv $OLD.before-postgres $OLD) и перезапустить службу.
DONE
