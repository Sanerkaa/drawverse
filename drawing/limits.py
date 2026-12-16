"""Счётчики попыток по адресу посетителя.

Общее место для всего, что с одного адреса не должно идти потоком: подбор
пароля, письма, новые аккаунты, новые комнаты. Сессией такое не ограничить —
её достаточно выбросить, — а по адресу счёт продолжается.

Счётчики живут в кеше. Кеш стоит держать в Redis: в памяти процесса любой
перезапуск снимал бы блокировку, а второй процесс не видел бы чужих попыток.
"""

from django.core.cache import cache

# Откуда приходит собственный nginx. Заголовку с адресом верим только от него.
LOCAL = frozenset({'127.0.0.1', '::1'})


def address(request):
    """Адрес посетителя: из заголовка за своим nginx, иначе из соединения.

    Заголовок ставит сам nginx, затирая присланное, и приходит от него всё с
    локального адреса. Без этой проверки адрес можно было бы просто назвать в
    запросе — и любой счётчик обходился бы сменой выдуманного адреса.
    """
    direct = request.META.get('REMOTE_ADDR', '')
    if direct in LOCAL:
        named = (request.META.get('HTTP_X_REAL_IP') or '').strip()
        if named:
            return named
    return direct or 'unknown'


def _key(what, request):
    return f'{what}:{address(request)}'


def seen(what, request):
    """Сколько попыток уже записано за этим адресом."""
    return cache.get(_key(what, request), 0)


def count(what, request, window):
    """Записывает попытку и возвращает, какая она по счёту."""
    key = _key(what, request)
    tally = cache.get(key, 0) + 1
    cache.set(key, tally, int(window.total_seconds()))
    return tally


def too_many(what, request, limit, window):
    """Правда, если с этого адреса пробуют чаще, чем можно.

    Попытка считается в любом случае: иначе, упёршись в предел, можно было бы
    продолжать бесплатно, пока окно не закончится.
    """
    return count(what, request, window) > limit
