import os
from pathlib import Path
import dj_database_url
from config.layers import channel_layers

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.getenv('DJANGO_DEBUG', '1') == '1'
SECRET_KEY = os.getenv('DJANGO_SECRET_KEY', '')
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError('Set DJANGO_SECRET_KEY for deployment')
    SECRET_KEY = 'local-development-only-do-not-deploy'
ALLOWED_HOSTS = os.getenv('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1,testserver').split(',')
if os.getenv('RENDER_EXTERNAL_HOSTNAME'):
    ALLOWED_HOSTS.append(os.environ['RENDER_EXTERNAL_HOSTNAME'])
# «daphne» стоит первым нарочно: так и runserver поднимает ASGI, и живой канал
# работает в разработке ровно так же, как на сервере.
INSTALLED_APPS = ['daphne', 'channels', 'django.contrib.auth', 'django.contrib.contenttypes', 'django.contrib.sessions', 'django.contrib.staticfiles', 'drawing']
MIDDLEWARE = ['django.middleware.security.SecurityMiddleware', 'whitenoise.middleware.WhiteNoiseMiddleware', 'django.contrib.sessions.middleware.SessionMiddleware', 'django.middleware.common.CommonMiddleware', 'django.middleware.csrf.CsrfViewMiddleware', 'django.contrib.auth.middleware.AuthenticationMiddleware', 'django.middleware.clickjacking.XFrameOptionsMiddleware']
ROOT_URLCONF = 'config.urls'
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'DIRS': [BASE_DIR / 'templates'], 'APP_DIRS': True, 'OPTIONS': {'context_processors': ['django.template.context_processors.request', 'django.contrib.auth.context_processors.auth', 'drawing.context.search']}}]
WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'
# Слой сообщений держит подписки на комнаты. С Redis они общие для всех
# процессов, без него — у каждого свои, и процесс тогда должен быть один.
REDIS_URL = os.getenv('REDIS_URL', '')
CHANNEL_LAYERS = channel_layers(REDIS_URL)
# Тот же Redis держит счётчики попыток по адресу. В памяти процесса они
# сгорали бы при каждом перезапуске, а это ровно то, что нужно подбирающему
# пароль: дождаться, пока сервер обновят.
if REDIS_URL:
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.redis.RedisCache', 'LOCATION': REDIS_URL}}
DATABASES = {'default': dj_database_url.config(default=f'sqlite:///{BASE_DIR / "db.sqlite3"}', conn_max_age=60)}
# Прежняя база на время переезда: из неё читает одна команда, `carryover`.
# Обычной работе она не нужна и в остальное время просто не задаётся.
OLD_DATABASE_URL = os.getenv('OLD_DATABASE_URL', '')
if OLD_DATABASE_URL:
    DATABASES['old'] = dj_database_url.parse(OLD_DATABASE_URL, conn_max_age=0)
for _database in DATABASES.values():
    if _database['ENGINE'].endswith('sqlite3'):
        # Холст опрашивают параллельно, поэтому журнал WAL: читатели не ждут пишущего.
        _database.setdefault('OPTIONS', {}).update(
            {'init_command': 'PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;',
             'transaction_mode': 'IMMEDIATE', 'timeout': 20})
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 8}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]
# Войти можно и по имени, и по почте: адрес помнят лучше имени. Проверку
# пароля это не меняет — меняется только то, как ищут человека.
AUTHENTICATION_BACKENDS = ['drawing.signin.EmailOrUsername']
LOGIN_URL = '/accounts/login/'
# Ссылка на смену пароля живёт сутки — столько же, сколько подтверждение почты.
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24
# Без настроек SMTP письма уходят в журнал сервера: код работает, почта подключается позже.
EMAIL_BACKEND = os.getenv('DJANGO_EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend')
EMAIL_HOST = os.getenv('EMAIL_HOST', '')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', '465'))
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_SSL = os.getenv('EMAIL_USE_SSL', '1') == '1'
EMAIL_USE_TLS = not EMAIL_USE_SSL and os.getenv('EMAIL_USE_TLS', '0') == '1'
EMAIL_TIMEOUT = 10
# Отправка по HTTP: на боксе закрыты все почтовые порты, наружу ходит только HTTPS.
RESEND_API_KEY = os.getenv('RESEND_API_KEY', '')
# Адрес API у Resend один на всех, без зон: строка нужна не для настройки, а
# чтобы проверка почты и отправка ходили в одно и то же место.
RESEND_URL = os.getenv('RESEND_URL', 'https://api.resend.com/emails')
UNISENDER_KEY = os.getenv('UNISENDER_KEY', '')
# Зона кабинета: go1 — Россия, go2 — Европа. Ключ работает только в своей зоне,
# в чужой сервер отвечает «пользователь не найден», как на выдуманный ключ.
UNISENDER_URL = os.getenv('UNISENDER_URL', 'https://go1.unisender.ru/ru/transactional/api/v1/email/send.json')
UNISENDER_NAME = os.getenv('UNISENDER_NAME', 'Draw Verse')
DEFAULT_FROM_EMAIL = os.getenv('DJANGO_FROM_EMAIL', EMAIL_HOST_USER or 'no-reply@example.ru')
# Кому писать о пятисотых. Пусто — писем нет, в журнале ошибки остаются.
# Коды подтверждения сайта в Яндекс Вебмастере и Google Search Console:
# их выдаёт кабинет поисковика, а страница кладёт в <head> сама.
GOOGLE_SITE_VERIFICATION = os.getenv('GOOGLE_SITE_VERIFICATION', '')
YANDEX_VERIFICATION = os.getenv('YANDEX_VERIFICATION', '')
ADMINS = [('Хозяин', item.strip()) for item in os.getenv('DJANGO_ADMIN_EMAIL', '').split(',') if item.strip()]
SERVER_EMAIL = DEFAULT_FROM_EMAIL
# Django своими силами шлёт письмо о каждой ошибке, но в журнал в боевом режиме
# не пишет ничего: там стоит условие «только при DEBUG». Выходит, что без почты
# ошибка исчезает бесследно, — поэтому журнал прописан явно и всегда.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {'plain': {'format': '{levelname} {asctime} {name} {message}', 'style': '{'}},
    'filters': {'rare': {'()': 'drawing.watch.Rare'}},
    'handlers': {
        'journal': {'class': 'logging.StreamHandler', 'formatter': 'plain'},
        'letter': {'class': 'django.utils.log.AdminEmailHandler', 'level': 'ERROR',
                   'include_html': False, 'filters': ['rare']},
    },
    'loggers': {
        'django': {'handlers': ['journal'], 'level': 'WARNING'},
        'django.request': {'handlers': ['journal', 'letter'], 'level': 'ERROR', 'propagate': False},
        'drawing': {'handlers': ['journal'], 'level': 'INFO'},
    },
}
# Куда увозить копии базы. Пусто — копии остаются на боксе и потерю бокса не
# переживут. Хранилище любое, понимающее S3; срок жизни копий задаётся правилом
# самого хранилища, поэтому ключам бокса хватает права класть.
BACKUP_ENDPOINT = os.getenv('BACKUP_ENDPOINT', '')
BACKUP_BUCKET = os.getenv('BACKUP_BUCKET', '')
BACKUP_REGION = os.getenv('BACKUP_REGION', 'ru-central1')
BACKUP_PREFIX = os.getenv('BACKUP_PREFIX', 'draw-verse')
BACKUP_KEY = os.getenv('BACKUP_KEY', '')
BACKUP_SECRET = os.getenv('BACKUP_SECRET', '')
LANGUAGE_CODE = 'ru-ru'
TIME_ZONE = 'Asia/Novosibirsk'
USE_TZ = True
STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
if not DEBUG:
    # Имя файла получает хеш содержимого: правка стилей или скрипта видна сразу,
    # а не когда у посетителя истечёт кеш.
    STORAGES = {
        'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
        'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'},
    }
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
DATA_UPLOAD_MAX_MEMORY_SIZE = 100_000
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
if not DEBUG:
    # Пока сертификата нет, сайт живёт по http: иначе редирект и secure-куки
    # закроют вход раньше, чем выпустится сертификат. После certbot ставим 1.
    HTTPS = os.getenv('DJANGO_HTTPS', '1') == '1'
    SESSION_COOKIE_SECURE = HTTPS
    CSRF_COOKIE_SECURE = HTTPS
    SECURE_SSL_REDIRECT = HTTPS
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_HSTS_SECONDS = 3600 if HTTPS else 0
