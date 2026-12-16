"""Чтение .env силами самого проекта.

Раньше настройки затаскивал шелл — `set -a; . ./.env`. Но .env не скрипт:
случайная скобка или звёздочка в пароле, и bash падает с синтаксической
ошибкой, а команда выглядит сломанной, хотя сломан только способ её запустить.
Systemd читает тот же файл своим разбором и не спотыкается — значит, дело не
в файле. Читаем его сами, тем же простым правилом «ключ=значение».

Окружение важнее файла: то, что уже задано снаружи, не перебиваем — так
systemd и рабочие скрипты остаются главными.
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def load(path=None):
    """Доносит строки из .env в окружение. Нет файла — молча ничего не делает."""
    path = Path(path or BASE_DIR / '.env')
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        name, _, value = line.partition('=')
        name, value = name.strip(), value.strip()
        # Кавычки вокруг значения — способ спрятать пробелы, а не часть пароля.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        os.environ.setdefault(name, value)
