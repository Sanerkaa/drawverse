# Виртуальный хостинг Спринтхоста

Проверено по базе знаний хостинга: Python-приложения запускаются модулем uWSGI для Apache, версия Python выбирается в панели.

## 1. Аккаунт и домен

1. Заведи аккаунт на тарифе X-1 — первые 30 дней бесплатно, оплачивать сразу не нужно.
2. Зарегистрируй домен в разделе «Домены» и привяжи его к аккаунту. Пока домена нет, всё то же самое работает на техническом адресе вида `login.xsph.ru`.
3. В разделе «Сайты» → «Веб-серверы» выбери для домена **uWSGI** и Python 3.11 или новее. По умолчанию сервер обрабатывает PHP, и без этой настройки проект не откроется.

## 2. Код и окружение

Подключись по SSH и собери окружение:

```bash
cd ~/domains/example.ru
git clone https://github.com/Sanerkaa/draw-together.git
pip install virtualenv --user
virtualenv --system-site-packages ~/python
source ~/python/bin/activate
pip install -r draw-together/requirements.txt
```

## 3. База данных

Создай PostgreSQL-базу в разделе «Базы данных» панели. SQLite не используем: на серверах хостинга её версия старше той, что нужна Django, и требует замены модуля.

## 4. Настройки

Создай файл `~/domains/example.ru/draw-together/.env` по образцу `.env.example`:

```text
DJANGO_DEBUG=0
DJANGO_SECRET_KEY=длинная-случайная-строка
DJANGO_ALLOWED_HOSTS=example.ru,www.example.ru
DATABASE_URL=postgresql://login_dbuser:пароль@localhost/login_db
```

Секрет сгенерируй локально: `python -c "import secrets; print(secrets.token_urlsafe(48))"`. В репозиторий `.env` не попадает.

## 5. Точка входа

Скопируй в корень сайта два файла из этой папки:

```bash
cp draw-together/deploy/sprinthost/site.wsgi ~/domains/example.ru/public_html/site.wsgi
cp draw-together/deploy/sprinthost/htaccess ~/domains/example.ru/public_html/.htaccess
```

В `site.wsgi` замени `username` на логин аккаунта и `example.ru` на свой домен.

## 6. Запуск

```bash
cd ~/domains/example.ru/draw-together
python manage.py migrate
python manage.py collectstatic --noinput
```

Статику отдаёт whitenoise внутри приложения, отдельная настройка Apache не нужна. Открой сайт: должна появиться главная страница. Ошибка 500 почти всегда означает опечатку в `.htaccess` или неверный путь в `site.wsgi`.

## 7. Обслуживание

В разделе «Планировщик задач» добавь ежедневный запуск:

```bash
~/python/bin/python ~/domains/example.ru/draw-together/manage.py purge_rooms --days 30
```

SSL включается в разделе «SSL» — бесплатный сертификат выпускается для домена автоматически.

## Про нагрузку

Хостинг раз в сутки проверяет потребление ресурсов и блокирует аккаунт за постоянное превышение тарифа или сильный разовый всплеск. Общий холст опрашивает сервер, пока открыта вкладка, поэтому следи за графиками в разделе «Мой тариф» первые дни. Если упрёшься в лимит — либо переходи на тариф выше, либо на VDS.
