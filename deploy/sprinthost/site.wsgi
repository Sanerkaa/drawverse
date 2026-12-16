"""Точка входа для uWSGI на виртуальном хостинге Спринтхоста.

Скопируй файл в корень сайта (~/domains/example.ru/public_html/) и поправь
три пути ниже под свой аккаунт. Переменные окружения панель управления не
задаёт, поэтому они читаются из файла .env рядом с проектом.
"""

import os
import sys
from pathlib import Path

LOGIN = 'username'
DOMAIN = 'example.ru'

HOME = Path('/home') / LOGIN
PROJECT = HOME / 'domains' / DOMAIN / 'draw-together'
ACTIVATE = HOME / 'python' / 'bin' / 'activate_this.py'

with open(ACTIVATE) as script:
    exec(script.read(), {'__file__': str(ACTIVATE)})

sys.path.insert(0, str(PROJECT))

settings = PROJECT / '.env'
if settings.exists():
    for line in settings.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            name, value = line.split('=', 1)
            os.environ.setdefault(name.strip(), value.strip())

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

from django.core.wsgi import get_wsgi_application  # noqa: E402

application = get_wsgi_application()
