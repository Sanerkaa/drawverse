"""Оповещение комнаты о том, что в ней что-то изменилось.

Слово уходит после записи, а не до неё: страница должна застать уже
сохранённое. Внутри транзакции `on_commit` дождётся её конца, снаружи —
выполнится сразу.

Слов три. «look» — просто повод сходить за изменениями; им обходится всё
редкое: слои, название комнаты, приход участника. «stroke» и «change» несут
рисунок целиком, чтобы ходить за ним не пришлось: это горячий путь, и на нём
каждый штрих стоил бы отдельного запроса каждому, кто сейчас в комнате.

У обоих «тяжёлых» слов есть, чем проверить, ничего ли не потерялось: у штриха
это номер предыдущего, у изменения — номер ревизии, который растёт по одному.
Не сошлось — страница просто идёт за изменениями обычным путём.
"""

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from .consumers import group_for


def _send(code, word):
    layer = get_channel_layer()
    if layer is None:
        return
    try:
        async_to_sync(layer.group_send)(group_for(code), {'type': 'room.event', 'word': word})
    except Exception:
        # Живой канал — ускорение, а не обязанность. Что бы с ним ни случилось,
        # рисунок уже сохранён, и опрос донесёт его так же, как доносил раньше.
        pass


def _later(code, word):
    transaction.on_commit(lambda: _send(code, word))


def _row(stroke):
    """Штрих в том же виде, в каком его отдаёт обычный запрос."""
    return {
        'id': stroke.pk,
        'client_id': str(stroke.client_id),
        'data': stroke.data,
        'layer': stroke.layer_id,
    }


def notify(code, revision=None):
    """Повод сходить за изменениями: что именно менялось, страница спросит сама."""
    _later(code, {'kind': 'look', 'rev': revision})


def notify_stroke(code, stroke, prev):
    """Новый штрих целиком. `prev` — номер предыдущего, по нему видно пропуск."""
    _later(code, {'kind': 'stroke', 'prev': prev, 'stroke': _row(stroke)})


def notify_change(code, revision, stroke):
    """Изменившийся штрих: дописанный, убранный или возвращённый."""
    _later(code, {'kind': 'change', 'rev': revision, 'change': dict(_row(stroke), hidden=stroke.hidden)})
