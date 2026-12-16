"""Точка входа ASGI: обычные страницы и живой канал комнаты в одном приложении.

WSGI остаётся рядом и продолжает работать — он не умеет только WebSocket.
Запускать нужно что-то одно: под ASGI страницы отдаются так же, как раньше.
"""

import os
from config.env import load

# Systemd и так передаёт .env службе; здесь — страховка для запуска вручную.
load()
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

from django.core.asgi import get_asgi_application  # noqa: E402

# Приложения должны подняться раньше маршрутов: потребитель тянет модели.
django_application = get_asgi_application()

from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from channels.security.websocket import AllowedHostsOriginValidator  # noqa: E402
from channels.sessions import SessionMiddlewareStack  # noqa: E402
from drawing.routing import websocket_urlpatterns  # noqa: E402

application = ProtocolTypeRouter({
    'http': django_application,
    # Ключ от комнаты лежит в сессии, поэтому она нужна и здесь. Проверка
    # источника — чтобы канал нельзя было открыть с чужой страницы: куки к
    # WebSocket браузер прикладывает те же, а Same-Origin на него не действует.
    'websocket': AllowedHostsOriginValidator(
        SessionMiddlewareStack(URLRouter(websocket_urlpatterns))
    ),
})
