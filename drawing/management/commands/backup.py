"""Резервная копия базы.

У SQLite копия снимается её же средствами, тем соединением, которым работает
сайт: копировать файл обычным `cp` нельзя — при журнале WAL свежие изменения
лежат отдельным файлом, и копия выходит вчерашней или битой. У PostgreSQL для
того же есть pg_dump, и звать его приходится снаружи.

Копия ложится на бокс, а потом, если задано куда, уезжает в хранилище. Пока не
уехала — она переживает испорченную миграцию и неудачную правку, но не потерю
самого бокса.
"""

import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone
from drawing import offsite

KEEP = 7
FOLDER = Path('/srv/draw-together/backups')
STAMP = '%Y-%m-%d-%H%M'
# Столько ждём pg_dump. База маленькая, и минуты хватает с запасом; ограничение
# нужно, чтобы зависший дамп не держал таймер до утра.
PATIENCE = 600


class Command(BaseCommand):
    help = 'Снять копию базы, увезти её и оставить только несколько последних'

    def add_arguments(self, parser):
        parser.add_argument('--into', default=str(FOLDER), help='Куда складывать копии.')
        parser.add_argument('--keep', type=int, default=KEEP, help='Сколько последних копий хранить на боксе.')
        parser.add_argument('--here', action='store_true', help='Только снять копию, никуда не увозить.')

    def handle(self, *args, **options):
        keep = options['keep']
        if keep < 1:
            raise CommandError('Хранить нужно хотя бы одну копию.')
        folder = Path(options['into'])
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise CommandError(f'Не получилось завести папку {folder}: {error}') from None

        suffix = '.sqlite3' if connection.vendor == 'sqlite' else '.dump'
        name = f"db-{timezone.localtime().strftime(STAMP)}{suffix}"
        # Сначала во временное имя: прерванная копия не должна выглядеть готовой.
        growing = folder / (name + '.part')
        try:
            self.take(growing)
            growing.replace(folder / name)
        except Exception:
            growing.unlink(missing_ok=True)
            raise

        made = folder / name
        self.stdout.write(f'Копия: {made} ({made.stat().st_size // 1024} КБ)')
        if not options['here']:
            self.carry_away(made, name)
        for old in self.extra(folder, suffix, keep):
            old.unlink(missing_ok=True)
            self.stdout.write(f'Убрана старая копия: {old.name}')

    def take(self, target):
        if connection.vendor == 'sqlite':
            return self.take_sqlite(target)
        if connection.vendor == 'postgresql':
            return self.take_postgres(target)
        raise CommandError(f'Копию базы {connection.vendor} снимать пока нечем.')

    @staticmethod
    def take_sqlite(target):
        connection.ensure_connection()
        try:
            copy = sqlite3.connect(target)
            try:
                connection.connection.backup(copy)
            finally:
                copy.close()
        except (OSError, sqlite3.Error) as error:
            raise CommandError(f'Копия не снялась: {error}') from None

    @staticmethod
    def take_postgres(target):
        """pg_dump в своём формате: он сжат и разворачивается pg_restore."""
        where = connection.settings_dict
        if shutil.which('pg_dump') is None:
            raise CommandError('Нет pg_dump. Поставь клиент PostgreSQL: apt install postgresql-client.')
        args = ['pg_dump', '--format=custom', '--no-owner', '--no-privileges', '--file', str(target)]
        for flag, value in (('--host', where.get('HOST')), ('--port', where.get('PORT')),
                            ('--username', where.get('USER'))):
            if value:
                args += [flag, str(value)]
        args.append(where['NAME'])
        env = dict(os.environ)
        if where.get('PASSWORD'):
            env['PGPASSWORD'] = where['PASSWORD']
        done = subprocess.run(args, env=env, capture_output=True, timeout=PATIENCE)
        if done.returncode != 0:
            raise CommandError('pg_dump отказал: ' + done.stderr.decode(errors='replace').strip())

    def carry_away(self, made, name):
        """Увозит копию в хранилище. Без настроек — молча остаётся на боксе."""
        if not offsite.configured():
            self.stdout.write('Хранилище не задано: копия остаётся на боксе и потерю бокса не переживёт.')
            return
        try:
            self.stdout.write(f'Уехала: {offsite.put(made, name)}')
        except Exception as error:
            # Копия уже снята, и это главное. Отправку разберём по журналу —
            # ронять из-за неё ежедневную уборку смысла нет.
            self.stderr.write(f'Увезти не получилось: {error}')

    @staticmethod
    def extra(folder, suffix, keep):
        """Копии сверх последних. Имя со временем, поэтому сортировки хватает."""
        copies = sorted(folder.glob(f'db-*{suffix}'), key=lambda path: path.name)
        return copies[:-keep] if len(copies) > keep else []
