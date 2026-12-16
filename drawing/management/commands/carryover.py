"""Переезд базы: переносит всё из прежней в нынешнюю, ничего не меняя по пути.

Способ нарочно простой — читаем строки одной базы теми же моделями и пишем в
другую. `dumpdata` с `loaddata` делают то же через файл, но на нём легко
споткнуться о кодировку или упереться в память, а сверять, всё ли доехало, всё
равно пришлось бы отдельно. Здесь счёт строк сверяется сразу и на месте.

Прежняя база задаётся переменной OLD_DATABASE_URL и только читается.
"""

from django.apps import apps
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import connections, transaction
from drawing.models import (
    Avatar, Brush, EmailCheck, Entry, Friendship, Game, Invite, Layer, Participant,
    Player, Room, Stroke, Visit, Work,
)

# Порядок важен: ссылка не может доехать раньше того, на что она ссылается.
ORDER = [
    User, Session, Room,
    Avatar, Brush, EmailCheck, Friendship, Work,
    Layer, Participant, Invite, Visit, Stroke,
    Game, Player, Entry,
]
BATCH = 500


class Command(BaseCommand):
    help = 'Перенести все строки из прежней базы (OLD_DATABASE_URL) в нынешнюю'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true',
                            help='Писать, даже если в нынешней базе уже что-то лежит.')

    def handle(self, *args, **options):
        if 'old' not in connections:
            raise CommandError('Не задан OLD_DATABASE_URL: откуда переезжать — неизвестно.')
        self.refuse_if_busy(options['force'])
        self.refuse_if_users_have_rights()

        with transaction.atomic(using='default'):
            for model in ORDER:
                self.carry(model)
        self.restart_counters()

        trouble = []
        for model in ORDER:
            there = model.objects.using('old').count()
            here = model.objects.using('default').count()
            self.stdout.write(f'{model.__name__}: {here} из {there}')
            if here != there:
                trouble.append(model.__name__)
        if trouble:
            raise CommandError('Доехало не всё: ' + ', '.join(trouble) + '. Нынешняя база не годится.')
        self.stdout.write(self.style.SUCCESS('Переезд закончен, счёт строк сошёлся.'))

    def refuse_if_busy(self, force):
        busy = [model.__name__ for model in ORDER if model.objects.using('default').exists()]
        if busy and not force:
            raise CommandError(
                'В нынешней базе уже есть строки: ' + ', '.join(busy) +
                '. Переезжают в пустую — если так и задумано, повтори с --force.')

    @staticmethod
    def refuse_if_users_have_rights():
        """Группы и права переносить нечем: их таблицы связей сюда не входят.

        На этом сайте их и не заводят, но промолчать было бы хуже всего: права
        пропали бы тихо, и заметили бы это, когда что-то перестало открываться.
        """
        with_rights = User.objects.using('old').filter(groups__isnull=False).exists() or \
            User.objects.using('old').filter(user_permissions__isnull=False).exists()
        if with_rights:
            raise CommandError('У кого-то из пользователей есть группы или права — перенеси их отдельно.')

    @staticmethod
    def carry(model):
        batch = []
        for row in model.objects.using('old').order_by('pk').iterator(chunk_size=BATCH):
            batch.append(row)
            if len(batch) >= BATCH:
                model.objects.using('default').bulk_create(batch)
                batch = []
        if batch:
            model.objects.using('default').bulk_create(batch)

    @staticmethod
    def restart_counters():
        """Счётчики номеров в PostgreSQL не знают о привезённых строках.

        Номера мы сохраняем как есть, а счётчик при этом остаётся на нуле — и
        первая же новая строка взяла бы занятый номер. SQLite такого не требует.
        """
        connection = connections['default']
        if connection.vendor != 'postgresql':
            return
        models = [model for label in ('auth', 'sessions', 'drawing')
                  for model in apps.get_app_config(label).get_models()]
        with connection.cursor() as cursor:
            for statement in connection.ops.sequence_reset_sql(no_style(), models):
                cursor.execute(statement)
