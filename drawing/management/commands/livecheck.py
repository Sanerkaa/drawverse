"""Проверка живого канала: работает ли слой сообщений и через что.

Отдельная команда нужна потому, что слой ломается тихо. Оповещение — дело
необязательное: не дошло, и ладно, опрос донесёт. Поэтому неправильный адрес
Redis или закрытый порт ничего не роняют, а просто отнимают скорость, и
заметить это по сайту нельзя. Здесь то же самое видно сразу.
"""

import asyncio
import uuid
from urllib.parse import urlsplit, urlunsplit
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from drawing.consumers import group_for
from drawing.models import Room

WAIT = 5


def without_password(url):
    """Адрес Redis для вывода: пароль в журнал попадать не должен."""
    parts = urlsplit(url)
    if not parts.password:
        return url
    host = parts.hostname or ''
    if parts.port:
        host = f'{host}:{parts.port}'
    return urlunsplit(parts._replace(netloc=f'{parts.username or ""}:***@{host}'))


async def roundtrip(layer, group):
    """Круг через слой: подписаться, послать себе, дождаться.

    Всё в одном заходе, потому что подписка и ожидание должны жить в одном
    цикле событий: у Redis соединение заводится под цикл, и разнесённые вызовы
    уехали бы по разным.
    """
    channel = await layer.new_channel()
    await layer.group_add(group, channel)
    try:
        await layer.group_send(group, {'type': 'room.event', 'word': {'kind': 'look', 'rev': 0}})
        return await asyncio.wait_for(layer.receive(channel), timeout=WAIT)
    finally:
        await layer.group_discard(group, channel)


class Command(BaseCommand):
    help = 'Проверить слой сообщений живого канала; с --room послать слово в комнату'

    def add_arguments(self, parser):
        parser.add_argument('--room', help='Код комнаты: послать в неё настоящее слово о перемене')

    def handle(self, *args, **options):
        layer = get_channel_layer()
        if layer is None:
            raise CommandError('Слой сообщений не настроен: CHANNEL_LAYERS пуст.')
        self.stdout.write(f"Слой: {settings.CHANNEL_LAYERS['default']['BACKEND']}")
        if settings.REDIS_URL:
            self.stdout.write(f'Redis: {without_password(settings.REDIS_URL)}')
        else:
            self.stdout.write('Redis не задан: подписки лежат в памяти процесса, и процесс должен быть один.')

        group = f'probe-{uuid.uuid4().hex[:12]}'
        try:
            answer = async_to_sync(roundtrip)(layer, group)
        except asyncio.TimeoutError:
            raise CommandError(f'Слово не вернулось за {WAIT} секунд. Слой принимает, но не отдаёт.') from None
        except OSError as error:
            raise CommandError(f'Не достучаться до слоя сообщений: {error}. Проверь адрес и то, что Redis запущен.') from None
        if answer.get('type') != 'room.event':
            raise CommandError(f'Вернулось не то, что посылали: {answer!r}.')
        self.stdout.write(self.style.SUCCESS('Круг замкнулся: слово ушло и вернулось.'))

        code = options['room']
        if not code:
            return
        try:
            room = Room.objects.filter(code=uuid.UUID(str(code))).first()
        except ValueError:
            raise CommandError('Код комнаты — это uuid из её ссылки.') from None
        if room is None:
            raise CommandError('Комнаты с таким кодом нет.')
        async_to_sync(layer.group_send)(
            group_for(room.code),
            {'type': 'room.event', 'word': {'kind': 'look', 'rev': room.revision}},
        )
        self.stdout.write(f'Слово послано в комнату {room.code}.')
        # Команда — отдельный процесс от сервера, и это главная проверка Redis:
        # в памяти одного процесса такое слово до чужих подписок не доберётся.
        self.stdout.write(
            'Открытая страница комнаты должна сходить за изменениями сразу. Если слой живёт '
            'в памяти, слово до сервера не дойдёт — это и есть разница, ради которой нужен Redis.'
        )
