"""Проверки настроек, которые иначе ломают сайт молча.

Молчащая поломка здесь одна и та же по природе: сайт открывается, рисунок
сохраняется, а до соседа ничего не доходит. Заметить такое по журналу нельзя,
поэтому спрашиваем на старте.
"""

import os
from django.conf import settings
from django.core.checks import Error, register


@register()
def workers_need_a_shared_layer(app_configs, **kwargs):
    """Что должно быть общим, прежде чем процессов станет больше одного.

    Подписки на комнаты и счётчики попыток лежат в кеше и слое сообщений: без
    Redis каждый процесс держит их у себя, и слово о перемене дойдёт лишь до
    того, кто попал на тот же процесс, что и рисующий. А в базу SQLite пишет
    один — остальные ждут очереди и ловят «database is locked».

    И то и другое ломается на ровном месте и не сразу, поэтому спрашиваем
    заранее и отказываемся запускаться.
    """
    try:
        workers = int(os.getenv('WEB_WORKERS', '1'))
    except ValueError:
        return [Error('WEB_WORKERS — это число рабочих процессов.', id='drawing.E002')]
    if workers <= 1:
        return []
    trouble = []
    if not settings.REDIS_URL:
        trouble.append(Error(
            f'Рабочих процессов {workers}, а REDIS_URL не задан.',
            hint='Подписки на комнаты и счётчики попыток лежали бы у каждого процесса свои, '
                 'и половина участников перестала бы получать новости. Задай REDIS_URL — '
                 'или оставь WEB_WORKERS=1.',
            id='drawing.E001',
        ))
    if 'sqlite' in settings.DATABASES['default']['ENGINE']:
        trouble.append(Error(
            f'Рабочих процессов {workers}, а база — SQLite.',
            hint='Писать в неё может только один: остальные будут ждать своей очереди и '
                 'ловить «database is locked» тем чаще, чем оживлённее рисуют. Переедь на '
                 'PostgreSQL (deploy/sprintbox/postgres.sh) — или оставь WEB_WORKERS=1.',
            id='drawing.E003',
        ))
    return trouble
