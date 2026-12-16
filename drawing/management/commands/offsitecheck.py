"""Проверка хранилища копий: доедет ли туда файл.

Нужна потому, что настоящую копию проверить нечем: ежедневная команда нарочно
не падает из-за хранилища — копия к тому времени уже снята, и ронять из-за
отправки уборку смысла нет. Отказ уходит в журнал, куда никто не смотрит.
Здесь же ответ хранилища виден сразу, и по коду возврата его можно проверить
из скрипта.
"""

import tempfile
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from ... import offsite


class Command(BaseCommand):
    help = 'Кладёт в хранилище пробный файл и говорит, куда он лёг'

    def handle(self, *args, **options):
        if not offsite.configured():
            raise CommandError(
                'Хранилище не задано. Нужны BACKUP_ENDPOINT, BACKUP_BUCKET, '
                'BACKUP_KEY и BACKUP_SECRET — без них копии остаются на боксе.')
        name = f'check-{timezone.now():%Y-%m-%d-%H%M%S}.txt'
        folder = Path(tempfile.mkdtemp())
        # Кладём осмысленный текст: файл останется лежать в корзине, пока его не
        # уберёт правило жизненного цикла, и пусть будет видно, откуда он.
        marker = folder / name
        marker.write_text(f'Draw Verse: проверка хранилища копий, {timezone.now():%Y-%m-%d %H:%M:%S}\n',
                          encoding='utf-8')
        try:
            where = offsite.put(marker, name)
        except Exception as error:
            # Ключ в сообщение не попадает: он едет в заголовке подписи.
            raise CommandError(f'Не доехало: {error}') from None
        finally:
            marker.unlink(missing_ok=True)
            folder.rmdir()
        self.stdout.write(self.style.SUCCESS(f'Доехало: {where}'))
        self.stdout.write('Копии базы будут уезжать туда же каждую ночь.')
