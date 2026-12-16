# VDS «Спринтбокс»

Бокс «Студент» за 140 ₽/мес: 1 ядро, 0,6 ГБ памяти, 7 ГБ NVMe, выделенный IPv4.

Дистрибутив — **Debian 13 «Trixie»**. Образы Ubuntu 26.04 в 0,6 ГБ памяти не помещаются, панель не даёт выбрать с ними дешёвые тарифы; команды у Debian те же самые.

Памяти мало, поэтому база — SQLite в режиме WAL, а не PostgreSQL: это экономит около 180 МБ, а нагрузка у нас write-light — одна запись на законченный штрих. Переезд на PostgreSQL потом — это смена одной переменной `DATABASE_URL` и перенос данных.

**Быстрый путь.** Всё, что описано ниже, делает один скрипт — скопируй его на бокс и запусти от root:

```bash
scp deploy/sprintbox/bootstrap.sh root@IP:/root/
ssh root@IP 'bash /root/bootstrap.sh <домен-или-IP>'
```

Повторный запуск обновляет код и перезапускает сервис. Дальше — то же самое по шагам, если хочется разобраться. Всё выполняется от root по SSH.

## 1. Система и пользователь

```bash
apt update && apt upgrade -y
apt install -y python3-venv python3-pip nginx certbot python3-certbot-nginx git
adduser --system --group --home /srv/draw-together draw
```

## 2. Код и окружение

```bash
git clone https://github.com/Sanerkaa/draw-together.git /srv/draw-together
cd /srv/draw-together
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Создай `/srv/draw-together/.env` по образцу `.env.example`. Файл читают systemd и сам проект, поэтому строки пишутся без кавычек и без `export`:

```text
DJANGO_DEBUG=0
DJANGO_SECRET_KEY=длинная-случайная-строка
DJANGO_ALLOWED_HOSTS=example.ru,www.example.ru
# DATABASE_URL не задаём: без неё используется SQLite в файле db.sqlite3
```

```bash
chown -R draw:draw /srv/draw-together
chmod 600 /srv/draw-together/.env
sudo -u draw .venv/bin/python manage.py migrate
sudo -u draw .venv/bin/python manage.py collectstatic --noinput
```

## 3. Запуск

```bash
cp deploy/sprintbox/draw-together.service /etc/systemd/system/
systemctl enable --now draw-together
systemctl status draw-together
```

## 4. Домен и HTTPS

Направь A-запись домена на IP бокса, затем:

```bash
cp deploy/sprintbox/nginx-site.conf /etc/nginx/sites-available/draw-together
ln -s /etc/nginx/sites-available/draw-together /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
certbot --nginx -d example.ru -d www.example.ru
```

Certbot сам пропишет пути к сертификату и настроит продление.

## Почта

Хостер закрывает исходящие почтовые порты бокса: не открываются 25, 465, 587 и 2525 — ни к Яндексу, ни к Спринтхосту, ни к почтовым сервисам. Пока их не откроют по заявке в поддержку, письма наружу не уйдут никаким SMTP.

HTTPS при этом открыт, поэтому письма уходят обычным запросом к транзакционному API. Рабочий сервис — Resend:

```text
DJANGO_EMAIL_BACKEND=drawing.mail.ResendBackend
RESEND_API_KEY=re_ключ-из-кабинета
DJANGO_FROM_EMAIL=no-reply@drawverse.ru
```

Адрес API у Resend один на всех, без зон, поэтому `RESEND_URL` задавать не нужно. Домен отправителя подтверждают в кабинете записями DKIM и SPF; пока он не подтверждён, письма уходят только на адрес, на который заведён кабинет. `manage.py mailcheck` спрашивает у сервиса список доменов и говорит, есть ли среди них наш.

Второй сервис — Unisender Go — остаётся в коде, и вернуться на него можно, не трогая код. Ключ нужен из кабинета **Unisender Go** (у обычного Unisender кабинет и ключи свои, к этому API они не подходят):

```text
DJANGO_EMAIL_BACKEND=drawing.mail.UnisenderBackend
UNISENDER_KEY=ключ
UNISENDER_URL=https://go2.unisender.ru/ru/transactional/api/v1/email/send.json
DJANGO_FROM_EMAIL=no-reply@drawverse.ru
```

Кабинеты Unisender Go разнесены по зонам: `go1.unisender.ru` — Россия, `go2.unisender.ru` — Европа. Ключ работает только в своей зоне, в чужой сервер отвечает `code 114, user not found` — ровно как на выдуманный ключ. Узнать свою зону можно перебором, ответ приходит сразу:

```bash
curl -s -X POST https://go2.unisender.ru/ru/transactional/api/v1/domain/list.json -H 'Content-Type: application/json' -H "X-API-KEY: $UNISENDER_KEY" -d '{"limit":10,"offset":0}'
```

Домен отправителя из `DJANGO_FROM_EMAIL` должен быть подтверждён в том же кабинете — семью DNS-записями (SPF, DKIM, DMARC, хеш проверки и делегирование `email` на `uns1–3.unisender.com`). Тот же запрос показывает, что из этого уже сошлось.

На бесплатном тарифе письма уходят **только на проверенные домены и адреса**: на чужой ящик сервис ответит `code 903, free_tier`. Чтобы писать кому угодно, аккаунт нужно активировать в кабинете. Команда `mailtest` показывает отказ дословно и добавляет подсказку.

Проверить, открылись ли порты, можно прямо с бокса:

```bash
timeout 6 bash -c 'cat < /dev/null > /dev/tcp/smtp.yandex.ru/465' && echo открыт || echo закрыт
```

Когда порты откроют: впиши в `/srv/draw-together/.env` пароль приложения в `EMAIL_HOST_PASSWORD`, раскомментируй его и строку `DJANGO_EMAIL_BACKEND`, перезапусти сервис и проверь отправку — команда рассказывает, куда письмо ушло и обо что споткнулось:

```bash
cd /srv/draw-together && sudo -u draw .venv/bin/python manage.py mailtest ты@example.ru
```

Остальные почтовые строки (сервер, порт, SSL, адрес отправителя) там уже прописаны.

Пока порты закрыты, подтверждение выдаётся вручную — ссылка живёт сутки и срабатывает один раз:

```bash
cd /srv/draw-together && sudo -u draw .venv/bin/python manage.py confirm_link ИМЯ
```

Письма с подтверждением до сих пор попадают и в журнал сервиса — их видно так:

```bash
journalctl -u draw-together | grep -A 8 'Подтверди почту'
```

Чтобы письма уходили адресатам, добавь в `/srv/draw-together/.env` почтовые строки из `.env.example` и перезапусти сервис:

```bash
systemctl restart draw-together
```

Нужен пароль приложения от почтовой службы, а не обычный пароль от ящика. Письма с нового адреса часто попадают в спам, пока у домена нет записей SPF, DKIM и DMARC, — это настраивается у того, кто обслуживает домен.

## 5. Обслуживание

Ежедневная уборка старых комнат живёт таймером systemd — его ставит `bootstrap.sh`. Посмотреть, когда он сработает и чем кончился прошлый раз:

```bash
systemctl list-timers draw-purge.timer; journalctl -u draw-purge.service -n 20 --no-pager
```

Раньше здесь было задание cron, и оно молча не работало: в образе Debian для бокса cron не установлен, а файл в `/etc/cron.d` без него просто лежит. Systemd на боксе есть заведомо, и таймер хотя бы видно.

Тем же таймером, часом раньше, снимается резервная копия базы — в `/srv/draw-together/backups`, последние семь. Копировать файл базы обычным `cp` нельзя: при журнале WAL свежие изменения лежат отдельно, и копия выходит вчерашней или битой, поэтому копию снимает сама SQLite. Снять копию руками и посмотреть, что есть:

```bash
cd /srv/draw-together && sudo -u draw .venv/bin/python manage.py backup && ls -lh backups/
```

Копия уезжает в хранилище, если в `.env` заданы `BACKUP_*` (см. ниже). Без них она остаётся на боксе: от испорченной миграции и неудачной правки это спасает, от потери бокса — нет, и команда говорит об этом прямо.

Восстановление: остановить службу, залить копию в базу, запустить обратно.

```bash
systemctl stop draw-together
sudo -u postgres pg_restore --clean --if-exists --no-owner -d drawverse /srv/draw-together/backups/db-ГГГГ-ММ-ДД-ЧЧММ.dump
systemctl start draw-together
```

## Куда уезжают копии

Подойдёт любое хранилище, понимающее S3. Проверялось с Yandex Object Storage — кабинет там на том же аккаунте, что и почта.

1. Заведи корзину, доступ закрытый.
2. Поставь ей правило жизненного цикла: удалять объекты старше тридцати дней. Сроком занимается хранилище, а не бокс, — так ключам бокса хватает права только класть, и взломанный бокс не сотрёт то, что уже уехало.
3. Заведи сервисный аккаунт с правом загрузки в эту корзину и получи ему статический ключ доступа: идентификатор и секрет.
4. Впиши в `/srv/draw-together/.env` и перезапусти службу:

```bash
BACKUP_ENDPOINT=https://storage.yandexcloud.net
BACKUP_BUCKET=имя-корзины
BACKUP_REGION=ru-central1
BACKUP_KEY=идентификатор
BACKUP_SECRET=секрет
```

Руками их вписывать не нужно — есть скрипт, который сперва проверяет ключи пробной отправкой и только потом пишет в `.env`. Половина настроек в файле хуже, чем их отсутствие: копия будет каждую ночь пытаться уехать и каждую ночь не уезжать.

```bash
bash /srv/draw-together/deploy/sprintbox/offsite.sh     https://storage.yandexcloud.net имя-корзины ru-central1 ИДЕНТИФИКАТОР СЕКРЕТ
```

Проверить потом, что копии всё ещё уезжают:

```bash
cd /srv/draw-together && sudo -u draw .venv/bin/python manage.py offsitecheck
```

### Без облака

Хранилище заводить необязательно. Копии на боксе снимаются в любом случае, и
последнюю можно просто забирать к себе:

```bash
bash deploy/fetch-backup.sh drawverse D:/копии-drawverse
```

То же самое из PowerShell, где `bash` не живёт, а `ssh` и `scp` есть свои:

```powershell
powershell -ExecutionPolicy Bypass -File deployetch-backup.ps1 -Into D:\копии-drawverse
```

Скрипт находит самую свежую копию, забирает её и сверяет размер с тем, что на
боксе: оборванный перенос оставляет файл на месте, только короче, а копия,
которая не разворачивается, хуже, чем её отсутствие.

Разница с хранилищем одна, но важная: копия свежа настолько, насколько недавно
ты эту команду запускала. Хранилище забирает сама себя каждую ночь.

Проверить, что ключи рабочие, не дожидаясь ночи:

```bash
cd /srv/draw-together && sudo -u draw .venv/bin/python manage.py backup
```

Она скажет, куда легла копия и уехала ли. Отказ хранилища копию не теряет: она уже снята и лежит на боксе.

## Переезд на PostgreSQL

Делается один раз и целиком скриптом. Он ставит и настраивает базу под тесный бокс, заводит пользователя, останавливает сайт, снимает прощальную копию, переносит строки со сверкой счёта и запускает сайт обратно:

```bash
bash /srv/draw-together/deploy/sprintbox/postgres.sh
```

Прежний файл базы остаётся рядом как `db.sqlite3.before-postgres`. Откат: убрать строку `DATABASE_URL` из `.env`, вернуть файл на место и перезапустить службу.

## Когда что-то ломается

О пятисотых сайт пишет на почту, если в `.env` задан `DJANGO_ADMIN_EMAIL`. Писем идёт не больше пяти в час: сломанная страница ломается на каждом заходе, и поток писем сжёг бы почтовую квоту за вечер, ничего нового не рассказав. В журнале при этом остаётся всё:

```bash
journalctl -u draw-together -p err -n 50 --no-pager
```

Обновление после изменений в репозитории:

Проще всего повторить `bootstrap.sh` — он для того и написан. Конфиг nginx он при этом не перезаписывает, если в нём уже прописан сертификат, но недостающий блок `/ws/` для живого канала дописывает отдельным скриптом — его можно запустить и сам по себе, повторный запуск ничего не делает:

```bash
bash /srv/draw-together/deploy/sprintbox/add-ws-location.sh
```

Вручную то же самое, что делает `bootstrap.sh` с кодом:

```bash
cd /srv/draw-together
# Деплой-ключ GitHub лежит у root, поэтому код тянет root, а не draw.
git pull --ff-only
chown -R draw:draw /srv/draw-together
sudo -u draw .venv/bin/pip install -r requirements.txt
sudo -u draw .venv/bin/python manage.py migrate
sudo -u draw .venv/bin/python manage.py collectstatic --noinput
install -m 644 deploy/sprintbox/draw-together.service /etc/systemd/system/draw-together.service
systemctl daemon-reload
systemctl restart draw-together
```

Строчка с `install` нужна, когда менялся сам файл службы, — например, когда она переехала с gunicorn на daphne.

Подставлять переменные шеллом (`set -a; . ./.env`) больше не нужно: `manage.py` читает `.env` сам. Так и задумано — файл не скрипт, и случайная скобка в ключе или пароле роняла `.` с синтаксической ошибкой, хотя systemd тот же файл читал спокойно.

## Мощность

Служба поднимается через daphne: WebSocket по WSGI не проходит, а живой канал комнаты нужен именно им. Страницы при этом отдаются так же, как отдавались gunicorn.

Подписки живого канала лежат в Redis — `bootstrap.sh` ставит его и дописывает `REDIS_URL` в `.env`. Слушает он только localhost, обращается к нему одно приложение. Проверить, что слой жив:

```bash
cd /srv/draw-together && sudo -u draw .venv/bin/python manage.py livecheck
```

С `--room <код-из-ссылки>` команда пошлёт в комнату настоящее слово о перемене. Команда — отдельный процесс от сервера, поэтому открытая страница комнаты, сходившая за изменениями, и есть доказательство, что подписки общие.

Рабочих процессов два, число задаётся строкой `WEB_WORKERS` в `.env`. Ядро на боксе одно, так что дело не в скорости: упавший рабочий больше не уносит с собой весь сайт, и один тяжёлый запрос не держит остальных.

Больше одного рабочего можно только вместе с `REDIS_URL` и не на SQLite: подписки на комнаты иначе будут у каждого свои и половина участников перестанет получать новости, а в файл базы писать может только один процесс. Сайт проверяет и то и другое сам и просто не запустится, сказав, что не так, — поэтому порядок выкладки не перепутать: `bootstrap.sh` ставит одного рабочего, второго добавляет `postgres.sh`, когда база переедет.

Памяти службе отмерено 320 МБ (`MemoryMax` в файле службы). Если рабочие её съедят, ядро прибьёт рабочего, а gunicorn поднимет его заново — это лучше, чем если ядро выберет базу. Менять это число стоит вместе с `WEB_WORKERS`: по полсотни мегабайт на рабочего плюс запас.

Посмотреть, сколько занято на самом деле:

```bash
systemctl status draw-together | head -5; free -m
```

Запас растёт и сам: пока у комнаты открыт живой канал, тихий опрос ходит вдвое с лишним реже прежнего.

Одно обращение к базе на запрос и два-три коротких — вот вся цена рисования; несколько десятков одновременно рисующих бокс держит.
