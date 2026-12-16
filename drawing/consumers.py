"""Живой канал комнаты.

Менять что-либо страница по-прежнему может только обычным запросом: у них одна
проверка прав, одна запись в базу и одни тесты, и терять это ради скорости не
хочется. Канал идёт в обратную сторону — рассказывает о переменах сразу, не
дожидаясь очередного круга опроса.

Редкое — слои, название комнаты, приход участника — едет поводом сходить за
изменениями: такого мало, и лишний запрос погоды не сделает. Штрихи едут
целиком, потому что это горячий путь: пока руку ведут, линия растёт по
нескольку раз в секунду, и каждый её кусок стоил бы отдельного запроса
каждому, кто сейчас в комнате.

Опрос при этом остаётся — он страхует потерянное событие и работает там, где
WebSocket не прошёл: за строгим прокси, в старом браузере.
"""

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

# Код закрытия: комнату не открывали по ссылке. Браузеру он нужен только чтобы
# не переподключаться без конца — своего смысла у числа нет.
NOT_IN_ROOM = 4403


def group_for(code):
    return f'room-{code}'


@database_sync_to_async
def allowed(session, code):
    """Ключ тот же, что у обычных запросов: комнату открывали по ссылке.

    Сессия читается из базы, поэтому спрашивать её нужно из потока, которому
    можно ходить в базу.
    """
    return bool(session and session.get(f'room_{code}'))


class RoomConsumer(AsyncJsonWebsocketConsumer):
    group = None

    async def connect(self):
        code = self.scope['url_route']['kwargs']['code']
        if self.channel_layer is None or not await allowed(self.scope.get('session'), code):
            await self.close(code=NOT_IN_ROOM)
            return
        self.group = group_for(code)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive_json(self, content, **kwargs):
        """Страница ничего не рассказывает каналу: всё, что она меняет, уходит запросом."""

    async def room_event(self, message):
        # Что именно приехало, разбирает страница: канал ничего не толкует.
        await self.send_json(message['word'])
