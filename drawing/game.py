"""Испорченный телефон: раздача заданий, смена фаз и финальный показ.

Отдельного планировщика нет: шаг закрывается на ближайшем запросе любого игрока,
когда все сдали работу или истёк срок. Для игры на несколько человек этого хватает,
а сервер не тратит время на фоновые задачи.
"""

import json
from datetime import timedelta
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from .models import Entry, Game, Player, Room
from .views import denied, joined, mark_seen, valid_stroke

TEXT_LIMIT = 120
PICTURE_LIMIT = 400
# Кого считать оставшимся за столом при сборе новой игры. Окно короче общего
# окна присутствия: игровая страница опрашивает сервер каждые несколько секунд,
# так что у того, кто и правда смотрит цепочки, отметка всегда свежая, а у
# закрывшего вкладку — нет. Длинное окно оставило бы за столом ушедшего, и весь
# его альбом вышел бы из пустых клеток.
STILL_HERE = timedelta(seconds=25)


def seconds_for(kind):
    return Game.PHRASE_SECONDS if kind == Game.PHRASE else Game.DRAWING_SECONDS


def open_step(game, step):
    """Открывает шаг: ставит фазу и срок сдачи."""
    kind = Game.kind_of(step)
    Game.objects.filter(pk=game.pk).update(
        state=kind, step=step, deadline=timezone.now() + timedelta(seconds=seconds_for(kind)),
    )
    game.refresh_from_db()
    return game


def close_step(game):
    """Добивает пропуски и переходит дальше, если шаг созрел."""
    if game.state in (Game.LOBBY, Game.DONE):
        return game
    players = game.seats()
    done = set(game.entries.filter(step=game.step).values_list('album', flat=True))
    expired = game.deadline is not None and timezone.now() >= game.deadline
    if len(done) < len(players) and not expired:
        return game
    with transaction.atomic():
        for album in range(len(players)):
            if album in done:
                continue
            # Не успел или ушёл — в альбоме остаётся пустая клетка, цепочка не рвётся.
            Entry.objects.get_or_create(
                game=game, album=album, step=game.step,
                defaults={'author': players[game.holder(album, game.step)], 'missed': True},
            )
        if game.step + 1 >= game.steps_total:
            Game.objects.filter(pk=game.pk).update(state=Game.DONE, deadline=None)
            game.refresh_from_db()
            return game
    return open_step(game, game.step + 1)


def player_of(game, participant):
    return game.players.filter(participant=participant).first()


def task_for(game, player):
    """Что игрок делает сейчас и что видит как исходник."""
    if game.state not in (Game.PHRASE, Game.DRAWING) or player is None:
        return None
    album = game.album_for(player.seat, game.step)
    source = game.entries.filter(album=album, step=game.step - 1).first() if game.step else None
    return {
        'album': album,
        'step': game.step,
        'kind': game.state,
        'done': game.entries.filter(album=album, step=game.step).exists(),
        'source': None if source is None else {
            'kind': Game.kind_of(game.step - 1),
            'text': source.text,
            'picture': source.picture,
            'missed': source.missed,
            'author': source.author.name if source.author else '',
        },
    }


# Пустой стол отвечает тем же набором полей, что и начатая игра: у страницы
# один разбор ответа на все случаи, и лобби не падает на комнате без игры.
EMPTY = {
    'state': 'none', 'step': 0, 'steps_total': 0, 'seconds_left': None, 'round': 0,
    'host': False, 'players': [], 'me': None, 'handed_in': 0, 'task': None,
}


def state_of(game, participant):
    player = player_of(game, participant)
    left = None
    if game.deadline is not None:
        left = max(0, int((game.deadline - timezone.now()).total_seconds()))
    return {
        'state': game.state,
        'step': game.step,
        'steps_total': game.steps_total,
        'seconds_left': left,
        'round': game.round,
        'host': str(game.host) == str(participant),
        'players': [{'name': row.name, 'seat': row.seat} for row in game.seats()],
        'me': None if player is None else player.seat,
        'handed_in': game.entries.filter(step=game.step).count() if game.state in (Game.PHRASE, Game.DRAWING) else 0,
        'task': task_for(game, player),
    }


@require_GET
def look(request, code):
    room = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    # Игра идёт в комнате, и сидящий за столом из комнаты не выходил.
    mark_seen(request, room, participant)
    game = getattr(room, 'game', None)
    if game is None:
        return JsonResponse(EMPTY)
    return JsonResponse(state_of(close_step(game), participant))


@require_POST
def gather(request, code):
    """Собирает игроков: первый вошедший становится ведущим."""
    room = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    try:
        name = ' '.join(str(json.loads(request.body or b'{}').get('name', '')).split())[:24]
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректное имя.'}, status=400)
    if not name:
        return JsonResponse({'error': 'Для игры нужно имя.'}, status=400)
    with transaction.atomic():
        game, _ = Game.objects.get_or_create(room=room, defaults={'host': participant})
        if game.state != Game.LOBBY:
            return JsonResponse({'error': 'Игра уже идёт — дождись конца.'}, status=409)
        row = player_of(game, participant)
        if row is not None:
            Player.objects.filter(pk=row.pk).update(name=name)
            return JsonResponse(state_of(game, participant))
        if game.players.count() >= Game.SEATS:
            return JsonResponse({'error': f'Больше {Game.SEATS} игроков не поместится.'}, status=409)
        try:
            Player.objects.create(game=game, participant=participant, name=name, seat=game.players.count())
        except IntegrityError:
            pass
    game.refresh_from_db()
    return JsonResponse(state_of(game, participant))


@require_POST
def begin(request, code):
    room = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    game = getattr(room, 'game', None)
    if game is None or str(game.host) != str(participant):
        return JsonResponse({'error': 'Начать игру может только тот, кто её собрал.'}, status=403)
    if game.state != Game.LOBBY:
        return JsonResponse({'error': 'Игра уже идёт.'}, status=409)
    count = game.players.count()
    if count < 2:
        return JsonResponse({'error': 'Вдвоём веселее: нужен хотя бы ещё один игрок.'}, status=409)
    Game.objects.filter(pk=game.pk).update(steps_total=count)
    game.refresh_from_db()
    return JsonResponse(state_of(open_step(game, 0), participant))


def still_here(room, participant):
    """Человек отмечался в комнате недавно — значит, вкладка открыта."""
    return room.participant_set.filter(
        code=participant, last_seen__gte=timezone.now() - STILL_HERE).exists()


def may_call_again(room, game, participant):
    """Зовёт на новую игру ведущий; если его уже нет — любой, кто ещё за столом.

    Место за столом у ушедшего остаётся до самого сбора новой игры, поэтому
    спрашиваем не про место, а про комнату. Без этого правила стол оставался бы
    заперт навсегда: ведущий закрыл вкладку, и позвать снова уже некому.
    """
    if str(game.host) == str(participant):
        return True
    return not still_here(room, game.host) and player_of(game, participant) is not None


@require_POST
def again(request, code):
    """Ещё одна игра в той же комнате: стол собирается заново.

    Цепочки прошлой игры при этом пропадают, и это нарочно: они показываются
    ровно до того, как кто-то позовёт играть снова. Хранить их дальше значило бы
    держать в базе рисунки всех когда-либо сыгранных партий.
    """
    room = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    # Позвавший остаётся за столом заведомо: запрос и есть доказательство.
    mark_seen(request, room, participant)
    game = getattr(room, 'game', None)
    if game is None:
        return JsonResponse({'error': 'Игра не начата.'}, status=404)
    game = close_step(game)
    if game.state != Game.DONE:
        return JsonResponse({'error': 'Позвать на новую игру можно, когда закончилась прежняя.'}, status=409)
    if not may_call_again(room, game, participant):
        return JsonResponse({'error': 'Позвать на новую игру может ведущий.'}, status=403)
    with transaction.atomic():
        game.entries.all().delete()
        # За столом остаются те, кто ещё в комнате: ушедшему альбом достался бы
        # всё равно, и вся его цепочка вышла бы из пустых клеток.
        here = set(room.participant_set.filter(
            last_seen__gte=timezone.now() - STILL_HERE).values_list('code', flat=True))
        game.players.exclude(participant__in=here).delete()
        # Места нумеруются подряд: по номеру места считается, чей альбом сейчас
        # у кого, и дырка в нумерации перепутала бы всех со всеми.
        for seat, row in enumerate(game.seats()):
            if row.seat != seat:
                Player.objects.filter(pk=row.pk).update(seat=seat)
        host = game.host if player_of(game, game.host) else None
        if host is None:
            seated = game.seats()
            host = seated[0].participant if seated else participant
        Game.objects.filter(pk=game.pk).update(
            state=Game.LOBBY, step=0, steps_total=0, deadline=None,
            round=game.round + 1, host=host,
        )
    game.refresh_from_db()
    return JsonResponse(state_of(game, participant))


def valid_picture(picture):
    return (
        isinstance(picture, list) and len(picture) <= PICTURE_LIMIT
        and all(valid_stroke(stroke, custom_brush=False) for stroke in picture)
    )


@require_POST
def hand_in(request, code):
    """Принимает фразу или рисунок на текущем шаге."""
    room = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    game = getattr(room, 'game', None)
    if game is None:
        return JsonResponse({'error': 'Игра не начата.'}, status=404)
    game = close_step(game)
    player = player_of(game, participant)
    if player is None or game.state not in (Game.PHRASE, Game.DRAWING):
        return JsonResponse({'error': 'Сейчас не твой ход.'}, status=409)
    try:
        body = json.loads(request.body or b'{}')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректные данные.'}, status=400)
    album = game.album_for(player.seat, game.step)
    if game.state == Game.PHRASE:
        text = ' '.join(str(body.get('text', '')).split())[:TEXT_LIMIT]
        if not text:
            return JsonResponse({'error': 'Напиши хоть что-нибудь.'}, status=400)
        fields = {'text': text, 'author': player}
    else:
        picture = body.get('picture')
        if not valid_picture(picture):
            return JsonResponse({'error': 'Рисунок не принят.'}, status=400)
        fields = {'picture': picture, 'author': player}
    # Повторная отправка переписывает своё же — это не считается новой клеткой.
    Entry.objects.update_or_create(game=game, album=album, step=game.step, defaults=fields)
    return JsonResponse(state_of(close_step(game), participant))


@require_GET
def albums(request, code):
    """Готовые цепочки показываем только когда игра закончилась."""
    room = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    game = getattr(room, 'game', None)
    if game is None:
        return JsonResponse({'error': 'Игра не начата.'}, status=404)
    game = close_step(game)
    if game.state != Game.DONE:
        return JsonResponse({'error': 'Цепочки покажем, когда все закончат.'}, status=409)
    players = game.seats()
    chains = []
    for album in range(len(players)):
        cells = []
        for row in game.entries.filter(album=album).order_by('step'):
            cells.append({
                'kind': Game.kind_of(row.step),
                'text': row.text,
                'picture': row.picture,
                'missed': row.missed,
                'author': row.author.name if row.author else '',
            })
        chains.append({'started_by': players[album].name, 'cells': cells})
    return JsonResponse({'albums': chains})
