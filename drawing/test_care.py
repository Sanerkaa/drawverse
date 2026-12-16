"""Присмотр за боевым экземпляром: копии базы и слышимость поломок."""

import logging
import os
import re
import sqlite3
import tempfile
from datetime import datetime
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from django.apps import apps
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.utils import OperationalError
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from . import offsite
from .checks import workers_need_a_shared_layer
from .management.commands.backup import Command as BackupCommand
from .management.commands.carryover import ORDER
from .models import Room, Work
from .watch import KEY, LETTERS, Rare


class BackupTests(TransactionTestCase):
    """Копия снимается тем же соединением, что работает с базой, поэтому тест
    идёт без объемлющей транзакции: с открытой записью встроенный в SQLite
    перенос страниц ждал бы её конца, а конца в обычном тесте не бывает."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def take(self, **options):
        out = StringIO()
        call_command('backup', into=str(self.folder), stdout=out, **options)
        return out.getvalue()

    def copies(self):
        return sorted(path.name for path in self.folder.glob('db-*.sqlite3'))

    def test_the_copy_is_a_whole_database(self):
        """Простой `cp` при журнале WAL даёт вчерашнюю или битую копию."""
        Room.objects.create(title='Друзья')
        self.take()
        self.assertEqual(len(self.copies()), 1)
        made = self.folder / self.copies()[0]
        reader = sqlite3.connect(f'file:{made}?mode=ro', uri=True)
        try:
            self.assertEqual(reader.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            titles = [row[0] for row in reader.execute('SELECT title FROM drawing_room')]
        finally:
            reader.close()
        self.assertEqual(titles, ['Друзья'])

    def test_only_the_last_few_are_kept(self):
        for number in range(4):
            # Имя копии со временем до минуты, поэтому в тесте кладём свои.
            (self.folder / f'db-2026-09-0{number + 1}-0300.sqlite3').write_bytes(b'')
        report = self.take(keep=2)
        self.assertEqual(len(self.copies()), 2)
        self.assertIn('Убрана старая копия', report)
        # Осталась сегодняшняя и самая свежая из прежних.
        self.assertIn('db-2026-09-04-0300.sqlite3', self.copies())
        self.assertNotIn('db-2026-09-01-0300.sqlite3', self.copies())

    def test_nothing_half_written_is_left_around(self):
        self.take()
        self.assertEqual(list(self.folder.glob('*.part')), [])

    def test_at_least_one_copy_must_be_kept(self):
        with self.assertRaises(CommandError):
            self.take(keep=0)


class OffsiteTests(TestCase):
    """Отправка копии в хранилище: подпись, адрес и что бывает при отказе."""

    KEYS = {
        'BACKUP_ENDPOINT': 'https://storage.example.net',
        'BACKUP_BUCKET': 'draw-verse-copies',
        'BACKUP_REGION': 'ru-central1',
        'BACKUP_PREFIX': 'db',
        'BACKUP_KEY': 'ключ',
        'BACKUP_SECRET': 'секрет',
    }

    def setUp(self):
        self.file = Path(tempfile.mkdtemp()) / 'db-2026-09-23-0300.dump'
        self.file.write_bytes(b'copy')

    def test_the_derived_key_matches_the_published_example(self):
        """Сверено с примером из описания подписи: свой счёт легко сойдётся сам с собой."""
        derived = offsite.signing_key(
            'wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY', '20150830', 'us-east-1', 'iam').hex()
        self.assertEqual(derived, 'c4afb1cc5771d871763a393e44b703571b55cc28424d1a5e86da6ed3c154a4b9')

    def test_without_settings_there_is_nowhere_to_send(self):
        with self.settings(BACKUP_ENDPOINT='', BACKUP_BUCKET='', BACKUP_KEY='', BACKUP_SECRET=''):
            self.assertFalse(offsite.configured())
        with self.settings(**self.KEYS):
            self.assertTrue(offsite.configured())

    def send(self):
        sent = {}

        def fake(request, timeout=None):
            sent['url'] = request.full_url
            sent['method'] = request.get_method()
            sent['headers'] = {name.lower(): value for name, value in request.headers.items()}
            sent['body'] = request.data
            answer = MagicMock()
            answer.__enter__ = lambda self: self
            answer.__exit__ = lambda self, *rest: False
            return answer

        with self.settings(**self.KEYS), patch('urllib.request.urlopen', side_effect=fake):
            offsite.put(self.file, self.file.name, when=datetime(2026, 9, 23, 3, 0, 0))
        return sent

    def test_the_copy_goes_to_its_own_place_in_the_bucket(self):
        sent = self.send()
        self.assertEqual(sent['method'], 'PUT')
        self.assertEqual(
            sent['url'],
            'https://storage.example.net/draw-verse-copies/db/db-2026-09-23-0300.dump')
        self.assertEqual(sent['body'], b'copy')

    def test_the_request_carries_a_signature_over_the_contents(self):
        sent = self.send()
        head = sent['headers']['authorization']
        self.assertIn('AWS4-HMAC-SHA256 Credential=ключ/20260923/ru-central1/s3/aws4_request', head)
        self.assertIn('SignedHeaders=host;x-amz-content-sha256;x-amz-date', head)
        # Хранилище пересчитает эту сумму само: подменённое по дороге не примут.
        self.assertEqual(sent['headers']['x-amz-content-sha256'], sha256(b'copy').hexdigest())
        self.assertEqual(sent['headers']['x-amz-date'], '20260923T030000Z')

    def test_it_works_without_being_told_the_time(self):
        """Ночью время никто не передаёт, и часы берутся свои.

        Проверять стоит именно это: во всех остальных проверках время задано
        нарочно, и сломанные часы прошли бы мимо них незамеченными.
        """
        sent = {}

        def fake(request, timeout=None):
            sent['when'] = request.headers['X-amz-date']
            answer = MagicMock()
            answer.__enter__ = lambda self: self
            answer.__exit__ = lambda self, *rest: False
            return answer

        with self.settings(**self.KEYS), patch('urllib.request.urlopen', side_effect=fake):
            offsite.put(self.file, self.file.name)
        self.assertRegex(sent['when'], r'^\d{8}T\d{6}Z$')

    def test_other_contents_are_another_signature(self):
        first = self.send()
        self.file.write_bytes(b'another copy')
        second = self.send()
        self.assertNotEqual(first['headers']['authorization'], second['headers']['authorization'])


class CarryingAwayTests(TransactionTestCase):
    """Копия снята — дальше её увозят, и это уже не должно ничего ломать."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def take(self, **options):
        out, err = StringIO(), StringIO()
        call_command('backup', into=str(self.folder), stdout=out, stderr=err, **options)
        return out.getvalue(), err.getvalue()

    def test_without_a_place_it_says_so_plainly(self):
        """Молчание тут хуже всего: копия есть, а от потери бокса не спасает."""
        report, _ = self.take()
        self.assertIn('копия остаётся на боксе', report)

    def test_a_refusal_to_send_does_not_lose_the_copy(self):
        with patch('drawing.offsite.configured', return_value=True), \
                patch('drawing.offsite.put', side_effect=OSError('хранилище молчит')):
            _, trouble = self.take()
        self.assertIn('Увезти не получилось', trouble)
        self.assertIn('хранилище молчит', trouble)
        self.assertEqual(len(list(self.folder.glob('db-*.sqlite3'))), 1)

    def test_it_can_be_told_to_keep_the_copy_at_home(self):
        with patch('drawing.offsite.put') as sender:
            self.take(here=True)
        sender.assert_not_called()

    def test_the_sent_copy_is_the_one_that_was_made(self):
        with patch('drawing.offsite.configured', return_value=True), \
                patch('drawing.offsite.put', return_value='https://где-то/копия') as sender:
            report, _ = self.take()
        made = next(iter(self.folder.glob('db-*.sqlite3')))
        self.assertEqual(sender.call_args.args[0], made)
        self.assertEqual(sender.call_args.args[1], made.name)
        self.assertIn('https://где-то/копия', report)


class PostgresBackupTests(TestCase):
    """Снимок PostgreSQL снимается снаружи, и позвать pg_dump надо правильно."""

    WHERE = {'NAME': 'drawverse', 'USER': 'draw', 'PASSWORD': 'тайна',
             'HOST': '127.0.0.1', 'PORT': '5432'}

    def run_dump(self, returncode=0, stderr=b'', which='/usr/bin/pg_dump'):
        stub = MagicMock(vendor='postgresql', settings_dict=self.WHERE)
        done = MagicMock(returncode=returncode, stderr=stderr)
        with patch('drawing.management.commands.backup.connection', stub), \
                patch('drawing.management.commands.backup.shutil.which', return_value=which), \
                patch('drawing.management.commands.backup.subprocess.run', return_value=done) as run:
            BackupCommand.take_postgres(Path('/tmp/copy.dump'))
        return run.call_args

    def test_the_dump_names_the_database_and_where_it_lives(self):
        args = self.run_dump().args[0]
        self.assertEqual(args[0], 'pg_dump')
        self.assertIn('--format=custom', args)
        self.assertEqual(args[-1], 'drawverse')
        self.assertIn('127.0.0.1', args)
        self.assertIn('draw', args)

    def test_the_password_goes_by_the_environment_not_the_command_line(self):
        """В командной строке её увидел бы любой, кто смотрит список процессов."""
        called = self.run_dump()
        self.assertEqual(called.kwargs['env']['PGPASSWORD'], 'тайна')
        self.assertNotIn('тайна', called.args[0])

    def test_a_refusal_is_repeated_word_for_word(self):
        with self.assertRaises(CommandError) as trouble:
            self.run_dump(returncode=1, stderr='role "draw" does not exist'.encode())
        self.assertIn('does not exist', str(trouble.exception))

    def test_a_missing_dumper_is_named_as_the_reason(self):
        with self.assertRaises(CommandError) as trouble:
            self.run_dump(which=None)
        self.assertIn('postgresql-client', str(trouble.exception))


class RareLetterTests(TestCase):
    """Письма о поломках: первые слышно, поток — нет."""

    def setUp(self):
        cache.clear()
        self.filter = Rare()
        self.record = logging.LogRecord('django.request', logging.ERROR, __file__, 1, 'упало', None, None)

    def test_the_first_letters_go_out(self):
        self.assertTrue(all(self.filter.filter(self.record) for _ in range(LETTERS)))

    def test_the_flood_after_them_does_not(self):
        """Сломанная страница ломается на каждом заходе, и это одно и то же."""
        for _ in range(LETTERS):
            self.filter.filter(self.record)
        self.assertFalse(self.filter.filter(self.record))
        self.assertFalse(self.filter.filter(self.record))

    def test_a_missing_cache_does_not_swallow_the_letter(self):
        """Экономия на письмах не стоит того, чтобы потерять единственное."""
        with patch('drawing.watch.cache') as broken:
            broken.add.side_effect = OSError('кеш не отвечает')
            self.assertTrue(self.filter.filter(self.record))

    def test_the_count_starts_over_after_the_window(self):
        for _ in range(LETTERS + 2):
            self.filter.filter(self.record)
        cache.delete(KEY)
        self.assertTrue(self.filter.filter(self.record))


def _shade(hex_colour):
    """Яркость цвета по тому же правилу, по которому её считают в вебе."""
    raw = hex_colour.lstrip('#')
    parts = [int(raw[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    straight = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * straight[0] + 0.7152 * straight[1] + 0.0722 * straight[2]


def contrast(one, other):
    light, dark = sorted((_shade(one), _shade(other)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


class ReadabilityTests(SimpleTestCase):
    """Цвета текста проверяются числом, а не на глаз.

    Подписи на панели рисуются десятым кеглем, и «приглушённый» цвет легко
    сделать настолько приглушённым, что его не прочитать. Правило для мелкого
    текста — четыре с половиной к одному.
    """

    NEEDED = 4.5

    def setUp(self):
        text = (Path(__file__).resolve().parent.parent / 'static' / 'css' / 'app.css').read_text(encoding='utf-8')
        self.colours = dict(re.findall(r'--([a-z]+):\s*(#[0-9a-fA-F]{6})', text))

    def test_the_tokens_are_all_there(self):
        self.assertLessEqual({'ink', 'muted', 'paper'}, set(self.colours))

    def test_quiet_text_is_still_readable_on_paper(self):
        self.assertGreaterEqual(contrast(self.colours['muted'], self.colours['paper']), self.NEEDED)

    def test_quiet_text_is_still_readable_on_white(self):
        """Панель и карточки белее бумаги, и на них тот же цвет выцветает сильнее."""
        self.assertGreaterEqual(contrast(self.colours['muted'], '#ffffff'), self.NEEDED)

    def test_ordinary_text_has_room_to_spare(self):
        self.assertGreaterEqual(contrast(self.colours['ink'], self.colours['paper']), 7)


class TouchTargetTests(SimpleTestCase):
    """На сенсорном экране кнопки рисования должны браться пальцем.

    Размер задан в стилях, поэтому и проверяется в стилях: условие про
    указатель — единственное место, где оно живёт, и потерять его легко.
    """

    def setUp(self):
        self.css = (Path(__file__).resolve().parent.parent / 'static' / 'css' / 'app.css').read_text(encoding='utf-8')

    def test_touch_screens_get_their_own_sizes(self):
        self.assertIn('@media(pointer:coarse)', self.css)

    def test_the_phone_puts_the_canvas_before_the_panel(self):
        """Иначе страница открывается панелью, а холст начинается ниже сгиба."""
        phone = self.css.split('@media(max-width:560px)', 1)[1]
        wrap = phone.split('.canvas-wrap {', 1)[1].split('}', 1)[0]
        self.assertIn('order:-1', wrap)
        self.assertIn('position:sticky', wrap)

    def test_nothing_around_the_canvas_becomes_a_window_of_its_own(self):
        """Прилипнуть холст может только внутри той же прокрутки, что и страница.

        `overflow:hidden` на любом блоке вокруг делает из него собственное окно
        прокрутки, и прилипать внутри него уже не к чему. Заметить это по виду
        стилей нельзя: холст просто перестаёт держаться верха.
        """
        for name in ('.workspace {', '.canvas-wrap {'):
            for rule in self.css.split(name)[1:]:
                self.assertNotIn('overflow:hidden', rule.split('}', 1)[0],
                                 f'{name} заводит своё окно прокрутки')

    def test_nothing_on_a_touch_screen_is_smaller_than_the_minimum(self):
        block = self.css.split('@media(pointer:coarse)', 1)[1]
        sizes = [int(value) for value in re.findall(r'(?:min-width|min-height|width|height):(\d+)px', block)]
        self.assertTrue(sizes, 'в правиле для сенсорного экрана не задано ни одного размера')
        self.assertGreaterEqual(min(sizes), 32)

class WorkshopWidthTests(SimpleTestCase):
    """Ширина страницы мастерской. Задана в стилях — там же и проверяется."""

    def setUp(self):
        self.css = (Path(__file__).resolve().parent.parent / 'static' / 'css' / 'app.css').read_text(encoding='utf-8')

    def test_the_workshop_is_wider_than_an_ordinary_page(self):
        """В мастерской смотрят на мазок, и лист должен быть крупным.

        На остальных страницах текст, и широкая колонка ему вредит — строку
        длиной в экран читать тяжело. Поэтому ширина не общая, а своя, и по
        краям от листа больше не остаётся места ещё на треть листа.
        """
        обычная = int(re.search(r'\.panel \{[^}]*?max-width:(\d+)px', self.css, re.S).group(1))
        мастерская = int(re.search(r'\.panel\.workshop \{[^}]*?max-width:(\d+)px', self.css, re.S).group(1))
        self.assertGreater(мастерская, обычная)

    def test_the_number_by_the_slider_has_a_place_of_its_own(self):
        """Иначе кнопка рядом дёргается на каждом движении ползунка.

        Подпись растёт, когда цифр становится две, и вся строка едет. Замерено:
        81 точка при «7» и 88 при «40», кнопка «Стереть лист» уезжала на семь.
        Цифры к тому же разной ширины — отсюда ещё точка дрожи между «10» и
        «40», поэтому мало постоянного места, нужны и одинаковые цифры.
        """
        место = re.search(r'\.sheet-width output \{([^}]*)\}', self.css, re.S).group(1)
        self.assertIn('min-width', место)
        self.assertIn('inline-block', место)
        цифры = re.search(r'\.tool-label output \{([^}]*)\}', self.css, re.S).group(1)
        self.assertIn('tabular-nums', цифры)

    def test_the_sheet_takes_whatever_the_page_gains(self):
        """Прибавку забирает лист: заготовкам и ползункам шире не становится."""
        колонки = re.search(r'\.workshop-grid \{[^}]*?grid-template-columns:([^;]+);', self.css, re.S).group(1)
        self.assertEqual(колонки.count('1fr'), 1, 'растягиваться должна ровно одна колонка')
        self.assertEqual(колонки.count('px'), 2, 'боковые колонки держат свою ширину')


class CarryoverTests(TestCase):
    """Переезд базы. Сам переезд проверяется на живых данных, здесь — порядок.

    Порядок в списке решает, доедут ли ссылки: строка не может лечь раньше той,
    на которую показывает. Забытая в списке таблица — тихая потеря всего, что в
    ней лежало, и заметить её по виду кода почти невозможно.
    """

    def test_nothing_from_the_app_is_forgotten(self):
        ours = set(apps.get_app_config('drawing').get_models())
        self.assertEqual(ours - set(ORDER), set(), 'эти таблицы никуда не переедут')

    def test_the_people_and_their_sessions_come_along(self):
        """Сессии везём вместе со всеми: иначе переезд выкинет всех из комнат."""
        self.assertIn(User, ORDER)
        self.assertIn(Session, ORDER)

    def test_every_row_arrives_after_what_it_points_at(self):
        place = {model: number for number, model in enumerate(ORDER)}
        for model in ORDER:
            for field in model._meta.fields:
                target = field.related_model
                if target in place:
                    self.assertLess(
                        place[target], place[model],
                        f'{model.__name__} ссылается на {target.__name__}, а едет раньше него')

    def test_without_a_source_it_refuses_to_start(self):
        with self.assertRaises(CommandError) as trouble:
            call_command('carryover', stdout=StringIO())
        self.assertIn('OLD_DATABASE_URL', str(trouble.exception))

class WorkerCheckTests(TestCase):
    """Несколько процессов без общего слоя ломаются тихо — поэтому не запускаются.

    Тихо — потому что сайт открывается, рисунок сохраняется, а слово о перемене
    доходит только до тех, кто попал на тот же процесс, что и рисующий. По
    журналу такое не видно вовсе.
    """

    REDIS = 'redis://127.0.0.1:6379/0'
    REAL_DATABASE = {'default': {'ENGINE': 'django.db.backends.postgresql', 'NAME': 'drawverse'}}

    def look(self, workers, redis='', databases=None):
        """Проверка ничего не спрашивает у базы, поэтому подменить её здесь безопасно."""
        keys = {'REDIS_URL': redis}
        if databases:
            keys['DATABASES'] = databases
        with patch.dict(os.environ, {'WEB_WORKERS': workers}), self.settings(**keys):
            return [item.id for item in workers_need_a_shared_layer(None)]

    def test_one_process_needs_nothing(self):
        self.assertEqual(self.look('1'), [])

    def test_several_processes_without_redis_are_refused(self):
        self.assertIn('drawing.E001', self.look('2', databases=self.REAL_DATABASE))

    def test_several_processes_on_a_file_database_are_refused(self):
        """Порядок выкладки иначе решал бы всё: рабочих двое, а база ещё в файле."""
        self.assertIn('drawing.E003', self.look('2', redis=self.REDIS))

    def test_both_reasons_are_named_at_once(self):
        """Чинить по одной, перезапуская и снова упираясь, — худший способ узнавать."""
        self.assertEqual(sorted(self.look('2')), ['drawing.E001', 'drawing.E003'])

    def test_several_processes_with_redis_and_a_real_database_are_fine(self):
        self.assertEqual(self.look('3', redis=self.REDIS, databases=self.REAL_DATABASE), [])

    def test_a_number_that_is_not_a_number_is_named_as_such(self):
        self.assertEqual(self.look('сколько-нибудь'), ['drawing.E002'])

class GameStrokeTests(SimpleTestCase):
    """Штрих в игре пересобирается по списку полей, а не копируется целиком.

    Список — не прихоть: в живом штрихе лежит и служебное вроде pointerId,
    которому на сервере делать нечего. Но забыть дописать в него новое поле
    очень легко, и пропажа выходит тихой: рисуешь — видишь, сдаёшь — не
    сохранилось. Так и случилось с плотностью.
    """

    def setUp(self):
        self.js = (Path(__file__).resolve().parent.parent / 'static' / 'js' / 'game.js').read_text(encoding='utf-8')

    @staticmethod
    def fields(block):
        return set(re.findall(r'(\w+):', block))

    def test_nothing_a_stroke_is_born_with_is_lost_when_it_is_handed_in(self):
        born = self.js.split('function newStroke(spot) {', 1)[1].split('}', 1)[0]
        kept = self.js.split('const done = {', 1)[1].split('};', 1)[0]
        self.assertTrue(self.fields(born), 'не нашлись поля рождающегося штриха')
        lost = self.fields(born) - self.fields(kept)
        self.assertEqual(lost, set(), f'эти поля не доживут до сдачи: {lost}')

    def test_density_is_among_them(self):
        kept = self.js.split('const done = {', 1)[1].split('};', 1)[0]
        self.assertIn('alpha', self.fields(kept))


class AsyncHandlerTests(SimpleTestCase):
    """В асинхронном обработчике currentTarget уже пуст.

    Браузер обнуляет его, как только кончилась синхронная часть обработчика,
    то есть на первом же await. Строчка вида `event.currentTarget.disabled =
    false` в finally после этого не возвращает кнопку, а падает, — и кнопка
    остаётся выключенной навсегда. Именно так и вышло с «позвать друга»:
    приглашение уходило, а позвать второго было уже нечем.
    """

    FILES = ['game.js', 'studio.js', 'works.js', 'faces.js', 'howto.js', 'sliders.js']

    def scripts(self):
        """Файлы без примечаний: правило о коде, а в примечаниях слово законно."""
        here = Path(__file__).resolve().parent.parent / 'static' / 'js'
        for name in self.FILES:
            path = here / name
            if path.exists():
                text = re.sub(r'/\*.*?\*/', '', path.read_text(encoding='utf-8'), flags=re.S)
                yield name, re.sub(r'(?m)^\s*//.*$', '', text)

    def test_no_async_listener_reaches_for_current_target(self):
        for name, text in self.scripts():
            for found in re.finditer(r'currentTarget', text):
                opened = text.rfind('addEventListener(', 0, found.start())
                head = text[opened:found.start()]
                self.assertNotIn('async', head,
                                 f'{name}: currentTarget в асинхронном обработчике — к await он уже пуст')


class LiveDrawingTests(SimpleTestCase):
    """Как быстро и каким весом растущая линия доезжает до соседа.

    Оба числа — про одно и то же: пока руку ведут, штрих уезжает целиком и по
    нескольку раз в секунду. Реже — линия у соседа растёт рывками; точнее —
    каждый кусок раздувается и в дорогу, и в базу.
    """

    def js(self, name):
        return (Path(__file__).resolve().parent.parent / 'static' / 'js' / name).read_text(encoding='utf-8')

    def test_a_piece_of_the_line_leaves_often_enough_to_look_alive(self):
        pause = int(re.search(r'const LIVE_PAUSE = (\d+);', self.js('studio.js')).group(1))
        self.assertLessEqual(pause, 200, 'реже пяти раз в секунду линия растёт рывками')

    def test_a_point_is_rounded_but_finer_than_a_pixel(self):
        """Точка едет долей стороны, и лишние знаки — это только вес.

        Четыре знака на самом большом холсте, который у нас бывает, дают треть
        пикселя: глазу невидимо, а вес точки падает вдвое с лишним.
        """
        round_to = int(re.search(r'const ROUND = (\d+);', self.js('paint.js')).group(1))
        self.assertIn('part((event.clientX', self.js('paint.js'))
        self.assertLess(Work.MAX_SIDE / round_to, 0.5, 'округление грубее половины пикселя — будет видно')

    def test_a_word_past_a_gap_is_still_put_on_the_canvas(self):
        """Пропуск вперёд — не повод выбрасывать то, что доехало.

        Когда двое рисуют разом, их куски перемежаются, и слово нет-нет да и
        придёт «через одно». Само изменение при этом целое: оно про один штрих
        и повторной укладки не боится. Раньше его выбрасывали и шли за
        изменениями — рука соседа замирала на треть секунды. Ревизию всё так же
        не двигаем: за пропущенным сходить придётся.
        """
        text = self.js('studio.js')
        хвост = text.split("if (word.kind === 'stroke' && word.stroke?.id <= after) return;", 1)[1]
        ставит = хвост.index('applyChanges([word.change])')
        идёт = хвост.index('nudge();')
        self.assertLess(ставит, идёт, 'изменение нужно положить до того, как идти за пропущенным')
        self.assertNotIn('rev = word.rev', хвост[:идёт])

    def test_a_word_about_what_we_already_know_costs_nothing(self):
        """Круг опроса часто узнаёт перемену первым, а следом её же шлёт канал.

        Раньше такое слово гнало страницу за изменениями заново — и растущая
        линия спотыкалась на ровном месте.
        """
        text = self.js('studio.js')
        self.assertIn('word.rev <= rev) return', text)
        self.assertIn('word.stroke?.id <= after) return', text)


class HealthTests(TestCase):
    """Ответ «жив» должен что-то значить.

    На него смотрит переезд на другую базу: systemd скажет «запущено» и про
    процесс, который не может прочесть ни строки, — а узнаешь об этом по первой
    открытой странице.
    """

    def test_it_says_ok_when_the_database_answers(self):
        self.assertEqual(self.client.get('/health/').json(), {'status': 'ok'})

    def test_it_refuses_when_the_database_does_not(self):
        with patch('django.db.backends.utils.CursorWrapper.execute', side_effect=OperationalError('нет связи')):
            with self.assertLogs('drawing.views', level='ERROR'):
                answer = self.client.get('/health/')
        self.assertEqual(answer.status_code, 503)

    def test_the_answer_keeps_the_connection_string_to_itself(self):
        """В журнал — подробности, наружу — только сам отказ: туда смотрит кто угодно."""
        беда = OperationalError('could not connect to server at 10.0.0.5, password=секрет')
        with patch('django.db.backends.utils.CursorWrapper.execute', side_effect=беда):
            with self.assertLogs('drawing.views', level='ERROR'):
                answer = self.client.get('/health/')
        self.assertNotIn('секрет', answer.content.decode())
        self.assertNotIn('10.0.0.5', answer.content.decode())


class OffsiteCheckTests(TestCase):
    """Пробная отправка. Настоящую проверить нечем: она нарочно не падает.

    Ежедневная копия к моменту отправки уже снята, и ронять из-за хранилища
    уборку смысла нет — отказ уходит в журнал. Поэтому для настройки нужна
    команда, у которой отказ виден сразу и по коду возврата.
    """

    KEYS = {
        'BACKUP_ENDPOINT': 'https://storage.example.net',
        'BACKUP_BUCKET': 'draw-verse-copies',
        'BACKUP_REGION': 'ru-central1',
        'BACKUP_PREFIX': 'db',
        'BACKUP_KEY': 'ключ',
        'BACKUP_SECRET': 'секрет',
    }

    def run_it(self):
        out = StringIO()
        call_command('offsitecheck', stdout=out)
        return out.getvalue()

    def test_without_settings_it_says_what_is_missing(self):
        with self.settings(BACKUP_ENDPOINT='', BACKUP_BUCKET='', BACKUP_KEY='', BACKUP_SECRET=''):
            with self.assertRaisesMessage(CommandError, 'BACKUP_ENDPOINT'):
                self.run_it()

    def test_it_puts_a_marker_where_the_copies_go(self):
        ушло = {}

        def fake(request, timeout=None):
            ушло['url'] = request.full_url
            ушло['body'] = request.data
            ответ = MagicMock()
            ответ.__enter__ = lambda self: self
            ответ.__exit__ = lambda self, *rest: False
            return ответ

        with self.settings(**self.KEYS), patch('urllib.request.urlopen', side_effect=fake):
            сказано = self.run_it()
        self.assertIn('https://storage.example.net/draw-verse-copies/db/check-', ушло['url'])
        self.assertIn('Draw Verse', ушло['body'].decode())
        self.assertIn('Доехало', сказано)

    def test_a_refusal_is_a_refusal_and_not_a_quiet_line_in_the_journal(self):
        """Ради этого команда и заведена: скрипт настройки смотрит на код возврата."""
        with self.settings(**self.KEYS), patch('urllib.request.urlopen', side_effect=OSError('отказ хранилища')):
            with self.assertRaisesMessage(CommandError, 'Не доехало'):
                self.run_it()

    def test_nothing_is_left_lying_around_afterwards(self):
        """Пробный файл — во временном каталоге, и он не должен там оставаться."""
        import tempfile
        before = set(Path(tempfile.gettempdir()).glob('*'))
        with self.settings(**self.KEYS), patch('urllib.request.urlopen', side_effect=OSError('отказ')):
            with self.assertRaises(CommandError):
                self.run_it()
        self.assertEqual(set(Path(tempfile.gettempdir()).glob('*')) - before, set())


class OffsiteNoticeTests(SimpleTestCase):
    """Про ненастроенное хранилище должно быть сказано там, где читают.

    Ежедневная команда говорит об этом каждую ночь — в журнал. Именно поэтому
    копии и не уезжали: сказано было, а увидеть негде.
    """

    def test_the_deploy_says_it_out_loud(self):
        script = (Path(__file__).resolve().parent.parent / 'deploy' / 'sprintbox' / 'bootstrap.sh').read_text(encoding='utf-8')
        хвост = script.split('==> Резервные копии базы', 1)[1]
        self.assertIn("grep -q '^BACKUP_KEY=' \"$APP/.env\"", хвост)
        self.assertIn('никуда не уезжают', хвост)
        self.assertIn('offsite.sh', хвост)
