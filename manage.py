import os
import sys

if __name__ == '__main__':
    # Настройки берём из .env сами: командам на сервере больше не нужен
    # хоровод из set -a и точки, об который спотыкались пароли со скобками.
    from config.env import load
    load()
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    from django.core.management import execute_from_command_line
    execute_from_command_line(sys.argv)
