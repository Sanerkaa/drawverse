"""Живой канал комнаты: кого он пускает и о чём успевает сказать."""

from io import StringIO
from uuid import uuid4
from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from config.asgi import application
from config.layers import channel_layers
from .management.commands.livecheck import without_password
from .models import Room

STROKE = {'color': '#5350b9', 'width': 6, 'points': [[0.2, 0.3], [0.5, 0.6]]}


async def word_of(channel, kind, tries=4):
    """Слово нужного вида. Рядом могут ехать другие: первый штрих человека, к
    примеру, заодно заводит ему слой, и о слое комната говорит отдельно."""
    for _ in range(tries):
        word = await channel.receive_json_from(timeout=5)
        if word['kind'] == kind:
            return word
    raise AssertionError(f'слово «{kind}» так и не пришло')


def listener(room, client=None):
    """Подключение к каналу комнаты. Без ключа сессии — как посторонний."""
    headers = [(b'origin', b'http://testserver'), (b'host', b'testserver')]
    if client is not None:
        headers.append((b'cookie', f"sessionid={client.cookies['sessionid'].value}".encode()))
    return WebsocketCommunicator(application, f'/ws/rooms/{room.code}/', headers=headers)


class LiveChannelTests(TransactionTestCase):
    async def test_a_stranger_is_not_let_in(self):
        """Ключ тот же, что у обычных запросов: комнату открывают по ссылке."""
        room = await sync_to_async(Room.objects.create)()
        joined, _ = await listener(room).connect()
        self.assertFalse(joined)

    async def test_a_new_stroke_is_announced_at_once(self):
        room = await sync_to_async(Room.objects.create)()
        watcher = Client()
        await sync_to_async(watcher.get)(reverse('room', args=[room.code]))
        channel = listener(room, watcher)
        joined, _ = await channel.connect()
        self.assertTrue(joined)

        painter = Client()
        await sync_to_async(painter.get)(reverse('room', args=[room.code]))
        await sync_to_async(painter.post)(
            reverse('strokes', args=[room.code]),
            {'client_id': str(uuid4()), 'data': STROKE}, content_type='application/json')

        word = await word_of(channel, 'stroke')
        # Штрих приезжает целиком: ходить за ним отдельным запросом не нужно.
        self.assertEqual(word['stroke']['data'], STROKE)
        self.assertEqual(word['prev'], 0, 'в пустой комнате предыдущего нет')
        await channel.disconnect()

    async def test_undo_is_announced_with_the_new_revision(self):
        """По ревизии страница поймёт, что у неё устарел не только список штрихов."""
        room = await sync_to_async(Room.objects.create)()
        painter = Client()
        await sync_to_async(painter.get)(reverse('room', args=[room.code]))
        await sync_to_async(painter.post)(
            reverse('strokes', args=[room.code]),
            {'client_id': str(uuid4()), 'data': STROKE}, content_type='application/json')

        channel = listener(room, painter)
        joined, _ = await channel.connect()
        self.assertTrue(joined)
        await sync_to_async(painter.post)(reverse('undo', args=[room.code]))
        word = await channel.receive_json_from(timeout=5)
        self.assertEqual(word['kind'], 'change')
        self.assertTrue(word['change']['hidden'])
        # Ревизия растёт по одному — по ней сосед и видит, что ничего не пропустил.
        self.assertGreater(word['rev'], 0)
        await channel.disconnect()

    async def test_a_newcomer_is_announced(self):
        """Кружок нового участника не должен ждать очередного круга опроса."""
        room = await sync_to_async(Room.objects.create)()
        watcher = Client()
        await sync_to_async(watcher.get)(reverse('room', args=[room.code]))
        await sync_to_async(watcher.get)(reverse('strokes', args=[room.code]))
        channel = listener(room, watcher)
        await channel.connect()
        self.assertTrue(await channel.receive_nothing(timeout=1))

        newcomer = Client()
        await sync_to_async(newcomer.get)(reverse('room', args=[room.code]))
        await sync_to_async(newcomer.get)(reverse('strokes', args=[room.code]))
        word = await channel.receive_json_from(timeout=5)
        # За кружками участников страница сходит сама: перечислять их незачем.
        self.assertEqual(word['kind'], 'look')
        await channel.disconnect()

    async def test_a_second_stroke_names_the_first_as_its_predecessor(self):
        """По номеру предыдущего сосед и понимает, что ничего не потерял."""
        room = await sync_to_async(Room.objects.create)()
        painter = Client()
        await sync_to_async(painter.get)(reverse('room', args=[room.code]))
        first = await sync_to_async(painter.post)(
            reverse('strokes', args=[room.code]),
            {'client_id': str(uuid4()), 'data': STROKE}, content_type='application/json')

        channel = listener(room, painter)
        await channel.connect()
        await sync_to_async(painter.post)(
            reverse('strokes', args=[room.code]),
            {'client_id': str(uuid4()), 'data': STROKE}, content_type='application/json')
        word = await channel.receive_json_from(timeout=5)
        self.assertEqual(word['prev'], first.json()['id'])

    async def test_a_growing_stroke_arrives_as_it_grows(self):
        """Пока рука ведёт линию, она уезжает кусками под одним номером."""
        room = await sync_to_async(Room.objects.create)()
        painter = Client()
        await sync_to_async(painter.get)(reverse('room', args=[room.code]))
        client_id = str(uuid4())
        await sync_to_async(painter.post)(
            reverse('strokes', args=[room.code]),
            {'client_id': client_id, 'data': STROKE}, content_type='application/json')

        channel = listener(room, painter)
        await channel.connect()
        longer = dict(STROKE, points=STROKE['points'] + [[0.9, 0.9]])
        await sync_to_async(painter.post)(
            reverse('strokes', args=[room.code]),
            {'client_id': client_id, 'data': longer}, content_type='application/json')
        word = await channel.receive_json_from(timeout=5)
        self.assertEqual(word['kind'], 'change')
        self.assertEqual(word['change']['data']['points'], longer['points'])
        self.assertFalse(word['change']['hidden'])

    async def test_clearing_everything_only_asks_to_look(self):
        """Штрихов может быть сотня: назвать их словом дороже, чем сходить."""
        room = await sync_to_async(Room.objects.create)()
        painter = Client()
        await sync_to_async(painter.get)(reverse('room', args=[room.code]))
        for _ in range(2):
            await sync_to_async(painter.post)(
                reverse('strokes', args=[room.code]),
                {'client_id': str(uuid4()), 'data': STROKE}, content_type='application/json')

        channel = listener(room, painter)
        await channel.connect()
        await sync_to_async(painter.post)(reverse('clear_mine', args=[room.code]))
        word = await channel.receive_json_from(timeout=5)
        self.assertEqual(word['kind'], 'look')

    async def test_a_new_layer_only_asks_to_look(self):
        room = await sync_to_async(Room.objects.create)()
        painter = Client()
        await sync_to_async(painter.get)(reverse('room', args=[room.code]))
        channel = listener(room, painter)
        await channel.connect()
        await sync_to_async(painter.post)(
            reverse('add_layer', args=[room.code]), {}, content_type='application/json')
        word = await channel.receive_json_from(timeout=5)
        self.assertEqual(word['kind'], 'look')

    async def test_nothing_is_said_to_a_different_room(self):
        """Комнаты не подслушивают друг друга: у каждой своя подписка."""
        here = await sync_to_async(Room.objects.create)()
        there = await sync_to_async(Room.objects.create)()
        watcher = Client()
        await sync_to_async(watcher.get)(reverse('room', args=[here.code]))
        channel = listener(here, watcher)
        await channel.connect()

        painter = Client()
        await sync_to_async(painter.get)(reverse('room', args=[there.code]))
        await sync_to_async(painter.post)(
            reverse('strokes', args=[there.code]),
            {'client_id': str(uuid4()), 'data': STROKE}, content_type='application/json')

        self.assertTrue(await channel.receive_nothing(timeout=1))
        await channel.disconnect()


class ChannelLayerChoiceTests(TestCase):
    """Какой слой сообщений достаётся комнате и от чего это зависит."""

    def test_memory_when_no_redis(self):
        chosen = channel_layers('')['default']
        self.assertEqual(chosen['BACKEND'], 'channels.layers.InMemoryChannelLayer')
        self.assertNotIn('CONFIG', chosen)

    def test_redis_when_the_address_is_given(self):
        chosen = channel_layers('redis://127.0.0.1:6379/0')['default']
        self.assertEqual(chosen['BACKEND'], 'channels_redis.core.RedisChannelLayer')
        self.assertEqual(chosen['CONFIG']['hosts'], ['redis://127.0.0.1:6379/0'])


class LiveCheckTests(TestCase):
    """Диагностика канала: слой ломается тихо, поэтому его спрашивают прямо."""

    def run_check(self, *args):
        out = StringIO()
        call_command('livecheck', *args, stdout=out)
        return out.getvalue()

    def test_the_word_goes_round(self):
        report = self.run_check()
        self.assertIn('InMemoryChannelLayer', report)
        self.assertIn('Круг замкнулся', report)

    def test_it_says_when_subscriptions_live_in_memory(self):
        """Это и есть ограничение на один процесс — о нём нужно знать заранее."""
        self.assertIn('процесс должен быть один', self.run_check())

    def test_a_word_can_be_sent_to_a_real_room(self):
        room = Room.objects.create()
        self.assertIn(str(room.code), self.run_check('--room', str(room.code)))

    def test_an_unknown_room_is_refused(self):
        with self.assertRaises(CommandError):
            self.run_check('--room', str(uuid4()))

    def test_a_room_code_is_a_uuid(self):
        with self.assertRaises(CommandError):
            self.run_check('--room', 'не-код')

    def test_the_redis_password_is_not_printed(self):
        """Вывод уходит в журнал, а в адресе Redis может стоять пароль."""
        hidden = without_password('redis://user:s3cret@10.0.0.2:6379/0')
        self.assertNotIn('s3cret', hidden)
        self.assertIn('10.0.0.2:6379', hidden)
        self.assertEqual(without_password('redis://127.0.0.1:6379/0'), 'redis://127.0.0.1:6379/0')
