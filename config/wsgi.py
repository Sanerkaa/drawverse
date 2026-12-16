import os
from django.core.wsgi import get_wsgi_application
from config.env import load

# Systemd и так передаёт .env службе; здесь — страховка для запуска вручную.
load()
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
application = get_wsgi_application()
