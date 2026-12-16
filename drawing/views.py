import base64
import binascii
import json
import logging
import math
import re
import uuid
from datetime import timedelta
from django.contrib.auth.models import User
from django.db import connections, transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.urls import reverse
from .events import notify, notify_change, notify_stroke
from .limits import too_many
from .models import Avatar, EmailCheck, Friendship, Game, Invite, Layer, Participant, Room, Stroke, Visit

# Сколько отметка присутствия считается свежей. Окно шире, чем шаг опроса:
# свёрнутая вкладка отмечается раз в десять секунд, и пара потерянных
# отметок подряд не должна выглядеть как уход из комнаты.
ONLINE_WINDOW = timedelta(seconds=45)
PRESENCE_REFRESH = timedelta(seconds=8)
PAGE_SIZE = 500
STROKE_LIMIT = 10000
NAME_LIMIT = 24
# Сколько комнат можно завести с одного адреса за час. Рисуют обычно в одной,
# поэтому запас щедрый: предел ловит не человека, а поток.
ROOMS_ALLOWED = 30
ROOM_WINDOW = timedelta(hours=1)
# Сколько секунд после создания комнаты кнопка ведёт в неё же, а не заводит
# новую. Столько живёт случайный второй щелчок, и столько же — желание нажать
# «Игру» сразу после «Комнаты».
ROOM_PAUSE = 10
TITLE_LIMIT = 60
# Кисти, которые умеет рисовать paint.js. Список закрытый: чужое имя означало бы
# штрих, который у соседа нарисуется не так, как у автора. Отсюда же берётся
# и список на панели — тогда показанное и принимаемое не разъедутся.
BRUSH_LIST = [
    ('brush', 'Кисть'),
    ('marker', 'Маркер'),
    ('pencil', 'Карандаш'),
    ('calligraphy', 'Перо'),
    ('spray', 'Распылитель'),
    ('watercolor', 'Акварель'),
]
BRUSHES = {name for name, _ in BRUSH_LIST}
# Своя кисть из мастерской. Имя у неё одно на всех, а разница — в числах, и
# числа едут в самом штрихе: сосед рисует чужой след, ничего о кисти не зная.
# Потому закрытый список кистей ей и не мешает.
CUSTOM_BRUSH = 'custom'
TIPS = {'round', 'square', 'flat'}
# Те же пределы стоят в paint.js, и они сверены тестом: разойдись они — в
# мастерской собиралась бы кисть, которую сервер потом не примет.
RECIPE = {
    'size': (0.2, 2),
    'passes': (1, 4),
    'shake': (0, 1),
    'grain': (0, 1),
    'fade': (0.05, 1),
    'angle': (0, 180),
}


def valid_recipe(value):
    """Рецепт своей кисти: кончик, шесть чисел в своих пределах — и ничего сверх.

    Лишние поля отбрасываем нарочно: рецепт едет в каждом штрихе и ложится в
    базу, и место для чужих данных в нём ни к чему.
    """
    stamp_fields = {'stamp', 'spacing', 'scatter', 'count', 'rotation'}
    if not isinstance(value, dict) or set(value) - set(RECIPE) - {'tip'} - stamp_fields:
        return False
    if set(value) & stamp_fields:
        if not isinstance(value.get('stamp'), str) or re.fullmatch(r'[A-Za-z0-9+/]{1366}==', value['stamp']) is None:
            return False
        for name, low, high in [('spacing', 0.2, 4), ('scatter', 0, 2), ('count', 1, 5), ('rotation', 0, 180)]:
            number = value.get(name)
            if type(number) not in (int, float) or not math.isfinite(number) or not low <= number <= high:
                return False
        if type(value['count']) is not int:
            return False
    if value.get('tip') not in TIPS:
        return False
    for name, (low, high) in RECIPE.items():
        number = value.get(name)
        if type(number) not in (int, float) or not math.isfinite(number) or not low <= number <= high:
            return False
    return True


def my_brushes(request):
    """Кисти хозяина — для списка на панели. Без входа их просто нет."""
    if not request.user.is_authenticated:
        return []
    return [{'id': row.pk, 'title': row.title, 'recipe': row.recipe} for row in request.user.brushes.all()]


@require_GET
def home(request):
    return render(request, 'home.html')


# Страницы, которые открыты всем и годятся для поиска. Комнаты сюда не входят
# нарочно: ссылка на комнату — ключ доступа, и в выдаче ей не место.
PUBLIC_PAGES = ['home', 'solo', 'brushes']


@require_GET
def robots(request):
    return render(request, 'robots.txt', {'site': request.build_absolute_uri('/').rstrip('/')},
                  content_type='text/plain; charset=utf-8')


@require_GET
def sitemap(request):
    pages = [request.build_absolute_uri(reverse(name)) for name in PUBLIC_PAGES]
    return render(request, 'sitemap.xml', {'pages': pages}, content_type='application/xml; charset=utf-8')


@require_GET
def solo(request):
    return render(request, 'studio.html', {'solo': True, 'brushes': BRUSH_LIST, 'mine': my_brushes(request)})


@require_POST
def create_room(request):
    """Новая комната. Кнопку жмут браузером, поэтому отвечаем ему по-человечески.

    Раньше повторный щелчок получал отказ в виде JSON — а форму отправляет сам
    браузер, и читать этот ответ некому: человек видел на весь экран строку со
    сбежавшими юникод-кодами вместо страницы.
    """
    last = request.session.get('room_created', 0)
    made = request.session.get('room_made')
    now = timezone.now().timestamp()
    # С главной можно начать сразу игрой: комната та же, открывается её игровая страница.
    door = 'play' if request.POST.get('next') == 'play' else 'room'
    if made and now - last < ROOM_PAUSE:
        # Двойной щелчок по кнопке — это одна комната, а не две: второй раз
        # уводим туда же, куда увёл первый. И «Игра» сразу после «Комнаты»
        # попадает не в новую комнату, а в игру этой же — она там и живёт.
        return redirect(door, code=made)
    # Пауза в сессии останавливает случайный двойной щелчок, но не того, кто
    # выбрасывает куки после каждой комнаты. Пустые комнаты место занимают, и
    # убирает их уборка только через месяц, — поэтому ещё и счёт по адресу.
    if too_many('rooms-made', request, ROOMS_ALLOWED, ROOM_WINDOW):
        return render(request, 'busy.html', {'allowed': ROOMS_ALLOWED}, status=429)
    title = request.POST.get('title', '').strip()[:TITLE_LIMIT] or 'Наша мастерская'
    room = Room.objects.create(title=title)
    request.session['room_created'] = now
    request.session['room_made'] = str(room.code)
    return redirect(door, code=room.code)


def enter(request, obj, code):
    """Пускает сессию в комнату: личный идентификатор и запись в историю.

    Страница игры и страница холста — два входа в одну комнату, поэтому
    открытие любой из них даёт одинаковый доступ.
    """
    if not request.session.session_key:
        request.session.create()
    request.session[f'room_{code}'] = True
    request.session.setdefault('participant', str(uuid.uuid4()))
    if request.user.is_authenticated:
        # Запоминаем комнату, чтобы её можно было найти потом в истории.
        Visit.objects.update_or_create(user=request.user, room=obj, defaults={'last_seen': timezone.now()})


@require_GET
def room(request, code):
    obj = get_object_or_404(Room, code=code)
    enter(request, obj, code)
    # Список друзей нужен прямо на странице: звать можно, не уходя с холста.
    company = Friendship.friends_of(request.user) if EmailCheck.confirmed_for(request.user) else []
    return render(request, 'studio.html', {
        'room': obj, 'company': company, 'brushes': BRUSH_LIST, 'mine': my_brushes(request)})


@require_GET
def play(request, code):
    """Страница игры. Ключ доступа тот же, что и у холста, — ссылка на комнату."""
    obj = get_object_or_404(Room, code=code)
    enter(request, obj, code)
    # Друзья нужны и здесь: команду для игры собирают в лобби, а не на холсте.
    company = Friendship.friends_of(request.user) if EmailCheck.confirmed_for(request.user) else []
    # Сроки шага нужны странице, чтобы рисовать круг таймера: пусть будут из одних рук.
    return render(request, 'game.html', {
        'room': obj, 'company': company,
        'phrase_seconds': Game.PHRASE_SECONDS, 'drawing_seconds': Game.DRAWING_SECONDS,
        'brushes': BRUSH_LIST,
    })


def joined(request, code):
    """Участник открывал эту комнату по ссылке и получил личный идентификатор."""
    if not request.session.get(f'room_{code}'):
        return None
    try:
        return uuid.UUID(str(request.session.get('participant')))
    except ValueError:
        fresh = uuid.uuid4()
        request.session['participant'] = str(fresh)
        return fresh


def denied():
    return JsonResponse({'error': 'Сначала открой комнату по ссылке.'}, status=403)


def presence(request, room_obj, participant):
    """Отмечает участника и возвращает тех, кто рисует сейчас.

    Опрос идёт постоянно, поэтому отметка пишется в базу не чаще раза в
    PRESENCE_REFRESH: на дешёвом хостинге лишняя запись на каждый запрос
    обходится дороже самого рисования.
    """
    now = timezone.now()
    recent = {
        row['code']: row
        for row in room_obj.participant_set.filter(last_seen__gte=now - ONLINE_WINDOW)
        .values('code', 'name', 'last_seen', 'user__username', 'user__avatar__updated_at')
    }
    mine = recent.get(participant)
    signed = request.user.is_authenticated
    # Появление участника — событие комнаты: без него соседи узнают о новом
    # кружке только на очередном круге опроса, а он теперь неторопливый.
    if mine is None:
        notify(room_obj.code, room_obj.revision)
    # Отметка могла появиться раньше входа — скажем, имя записали до него.
    # Тогда строку нужно поправить сразу, иначе аватар ждал бы следующего круга.
    stale = mine is None or now - mine['last_seen'] >= PRESENCE_REFRESH
    fresh = None
    if stale or (signed and not mine['user__username']):
        # Аккаунт запоминаем вместе с отметкой: по нему участник получит аватар.
        fresh, _ = Participant.objects.update_or_create(
            room=room_obj, code=participant,
            defaults={'last_seen': now, 'user': request.user if signed else None},
        )
        if mine is not None and signed:
            mine['user__username'] = request.user.username
            avatar = getattr(request.user, 'avatar', None)
            mine['user__avatar__updated_at'] = avatar.updated_at if avatar else None
    # В шапке комнаты у каждого кружок: у вошедшего — аватар, у гостя — буква.
    people = [
        {
            'name': row['name'],
            'mine': code == participant,
            # Имя аккаунта нужно, чтобы позвать человека в друзья прямо из комнаты.
            'account': row['user__username'],
            # Время правки в адресе: браузер держит картинку в кеше, пока её не сменили.
            'avatar': None if not row['user__avatar__updated_at'] else
            f"{reverse('avatar', args=[row['user__username']])}?v={int(row['user__avatar__updated_at'].timestamp())}",
        }
        for code, row in sorted(recent.items(), key=lambda pair: (not pair[1]['name'], pair[1]['name']))
    ]
    names = sorted(item['name'] for item in recent.values() if item['name'])
    if mine is None:
        # Отметка не попала в окно — например, вкладку сворачивали. Строка в базе
        # при этом никуда не делась, и подставлять вместо её имени пустоту значит
        # мигнуть у человека «без имени» ровно на один круг опроса.
        avatar = getattr(request.user, 'avatar', None) if signed else None
        people.append({
            'name': fresh.name if fresh else '',
            'mine': True,
            'account': request.user.username if signed else None,
            'avatar': None if avatar is None else
            f"{reverse('avatar', args=[request.user.username])}?v={int(avatar.updated_at.timestamp())}",
        })
        if fresh and fresh.name:
            names = sorted(names + [fresh.name])
    return len(recent) + (0 if mine else 1), names, people


def mark_seen(request, room_obj, participant):
    """Отметка присутствия без списка участников.

    Игровая странница комнату не опрашивает: у неё свой обмен. Без этой отметки
    человек, ушедший играть, пропадал из кружков в холсте, хотя из комнаты не
    выходил, — и с ним же пропадало место за столом при сборе новой игры.
    """
    row = room_obj.participant_set.filter(code=participant).first()
    if row is not None and timezone.now() - row.last_seen < PRESENCE_REFRESH:
        return
    Participant.objects.update_or_create(
        room=room_obj, code=participant,
        defaults={'user': request.user if request.user.is_authenticated else None},
    )


def layer_rows(room_obj, participant):
    """Список слоёв комнаты: чужие видно, но распоряжаться можно только своими."""
    return [
        {'id': row.pk, 'title': row.title, 'position': row.position,
         'hidden': row.hidden, 'mine': row.owner == participant}
        for row in room_obj.layer_set.all()
    ]


def bump(room_obj):
    """Изменение слоёв — такое же событие комнаты, как и скрытие штриха."""
    revision = room_obj.revision + 1
    Room.objects.filter(pk=room_obj.pk).update(revision=revision, last_active_at=timezone.now())
    notify(room_obj.code, revision)
    return revision


def default_layer(room_obj, participant):
    """Слой, в который попадают штрихи, пока человек не завёл свои.

    Появление слоя поднимает ревизию комнаты: иначе остальные о нём не узнают,
    а новый участник не получит список слоёв вовсе.
    """
    row = room_obj.layer_set.filter(owner=participant).first()
    if row is None:
        row = Layer.objects.create(room=room_obj, owner=participant, title='Мой слой', position=0)
        bump(room_obj)
    return row


def own_layer(room_obj, participant, pk):
    return room_obj.layer_set.filter(pk=pk, owner=participant).first()


# Сколько живёт незаконченный штрих. Пока рука ведёт линию, её присылают по
# кусочкам под одним и тем же client_id; всё, что старше, дописывать уже нельзя —
# иначе по чужой ссылке можно было бы переписать давно нарисованное.
GROWING = timedelta(seconds=60)


def grow(room_obj, stroke, participant, data):
    """Дописывает незаконченный штрих: линию видно у соседей, пока её ведут.

    Повторная отправка того же штриха — обычное дело и при потере связи, поэтому
    принимаем только то, что длиннее уже сохранённого. Тогда порядок, в котором
    кусочки доедут, перестаёт иметь значение: короткий не затрёт длинный.
    """
    if stroke.author != participant or timezone.now() - stroke.created_at > GROWING:
        return room_obj.revision
    if len(data.get('points', [])) < len(stroke.data.get('points', [])):
        return room_obj.revision
    revision = room_obj.revision + 1
    # Растущий штрих едет остальным тем же путём, что и скрытый или возвращённый:
    # по ревизии комнаты. Отдельного канала ради этого заводить не нужно.
    Stroke.objects.filter(pk=stroke.pk).update(data=data, state_rev=revision)
    Room.objects.filter(pk=room_obj.pk).update(revision=revision, last_active_at=timezone.now())
    # Соседям уезжает сам подросший штрих: за ним не нужно ходить отдельно, а
    # приходят такие куски по нескольку раз в секунду на каждую ведомую линию.
    stroke.data, stroke.state_rev = data, revision
    notify_change(room_obj.code, revision, stroke)
    return revision


def valid_stroke(data, custom_brush=True):
    if not isinstance(data, dict):
        return False
    points = data.get('points')
    width = data.get('width')
    # Ластик вырезает нарисованное в своём слое, поэтому это отдельный признак, а не белый цвет.
    if not isinstance(data.get('erase', False), bool):
        return False
    # Заливка — тоже штрих, только из одной точки: порядок и отмена у неё общие с остальными.
    if not isinstance(data.get('fill', False), bool):
        return False
    # Кисть необязательна: у нарисованного до её появления её просто нет.
    brush, own = data.get('brush'), data.get('recipe')
    if brush == CUSTOM_BRUSH:
        # Своя кисть — только на холстах. В игре у всех один и тот же набор, и
        # приносить туда свою значит рисовать тем, чего у соседа нет.
        if not custom_brush or not valid_recipe(own):
            return False
    elif brush is not None and brush not in BRUSHES:
        return False
    elif own is not None:
        # Рецепт без своей кисти рисовать нечем: он бы просто лежал в базе.
        return False
    # Прозрачность необязательна: у штрихов, нарисованных до её появления, её нет.
    alpha = data.get('alpha', 1)
    if type(alpha) not in (int, float) or not math.isfinite(alpha) or not 0.05 <= alpha <= 1:
        return False
    return (
        isinstance(data.get('color'), str)
        and re.fullmatch(r'#[0-9a-fA-F]{6}', data['color']) is not None
        and type(width) in (int, float) and math.isfinite(width) and 1 <= width <= 40
        and isinstance(points, list) and 1 <= len(points) <= 2000
        and all(isinstance(p, list) and len(p) == 2 and all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in p) for p in points)
    )


@require_http_methods(['GET', 'POST'])
def strokes(request, code):
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    if request.method == 'GET':
        try:
            after = int(request.GET.get('after', '0'))
            since = int(request.GET.get('rev', '0'))
            if after < 0 or since < 0:
                raise ValueError
        except ValueError:
            return JsonResponse({'error': 'Некорректный номер события.'}, status=400)
        online, names, people = presence(request, obj, participant)
        rows = list(
            obj.stroke_set.filter(id__gt=after, hidden=False)
            .order_by('id').values('id', 'client_id', 'data', 'layer')[:PAGE_SIZE]
        )
        # Ревизия клиента совпала с комнатой — значит, видимость штрихов не менялась.
        changes = list(
            obj.stroke_set.filter(state_rev__gt=since).order_by('state_rev', 'id')
            .values('id', 'client_id', 'data', 'hidden', 'layer')[:PAGE_SIZE]
        ) if since < obj.revision else []
        return JsonResponse({
            'strokes': rows,
            'more': len(rows) == PAGE_SIZE,
            'changes': changes,
            'rev': obj.revision,
            'online': online,
            'names': names,
            'people': people,
            'title': obj.title,
            # Список слоёв нужен только когда что-то поменялось: обычный опрос не платит за него.
            'layers': layer_rows(obj, participant) if since < obj.revision else None,
        })
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict) or not valid_stroke(body.get('data')):
            raise ValueError
        client_id = uuid.UUID(str(body.get('client_id', '')))
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректные данные рисунка.'}, status=400)
    with transaction.atomic():
        obj = Room.objects.select_for_update().get(pk=obj.pk)
        existing = obj.stroke_set.filter(client_id=client_id).first()
        if existing:
            return JsonResponse({'id': existing.pk, 'rev': grow(obj, existing, participant, body['data'])})
        if obj.stroke_set.count() >= STROKE_LIMIT:
            return JsonResponse({'error': 'Холст заполнен. Скачай рисунок и создай новую комнату.'}, status=409)
        if obj.stroke_set.filter(created_at__gte=timezone.now() - timedelta(seconds=1)).count() >= 30:
            return JsonResponse({'error': 'Слишком много штрихов. Попробуем ещё раз.'}, status=429)
        target = own_layer(obj, participant, body.get('layer')) or default_layer(obj, participant)
        # Номер предыдущего штриха — то, чем сосед проверит, что ничего не
        # пропустил: у него самого он лежит как граница уже полученного.
        prev = obj.stroke_set.order_by('-id').values_list('id', flat=True).first() or 0
        stroke = Stroke.objects.create(room=obj, layer=target, client_id=client_id, data=body['data'], author=participant)
        Room.objects.filter(pk=obj.pk).update(last_active_at=timezone.now())
    notify_stroke(obj.code, stroke, prev)
    return JsonResponse({'id': stroke.pk}, status=201)


@require_POST
def beat(request, code):
    """Короткая отметка «я ещё здесь» из вкладки, которую не видно.

    Спрятанная вкладка нарочно не опрашивает комнату: рисовать в ней некому, а
    возить штрихи в невидимый холст незачем. Но присутствие держалось ровно этим
    опросом — стоило отвлечься на другую вкладку на полминуты, и соседи видели,
    что человек ушёл, хотя комнату он не закрывал. Поэтому отметка отделена от
    рисунка: один короткий запрос, без штрихов, слоёв и списка участников.
    """
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    seat = obj.participant_set.filter(code=participant, last_seen__gte=timezone.now() - ONLINE_WINDOW)
    # Пока место за человеком, отметка никого не касается и молчит. А вот
    # возвращение из долгой тишины соседям показать надо.
    returning = not seat.exists()
    Participant.objects.update_or_create(
        room=obj, code=participant,
        defaults={'user': request.user if request.user.is_authenticated else None},
    )
    if returning:
        notify(obj.code, obj.revision)
    return JsonResponse({'ok': True})


@require_POST
def leave_room(request, code):
    """Выйти из комнаты: отметка присутствия снимается сразу, а не через полминуты.

    Нарисованное остаётся — оно принадлежит комнате, а не гостю. Вернуться можно
    по той же ссылке, поэтому ничего прощального здесь не происходит.
    """
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is not None:
        obj.participant_set.filter(code=participant).delete()
        request.session.pop(f'room_{code}', None)
        notify(obj.code, obj.revision)
    return redirect('home')


def switch(room_obj, participant, hide, only_last):
    """Прячет или возвращает собственные штрихи, поднимая ревизию комнаты один раз."""
    target = None
    with transaction.atomic():
        room_obj = Room.objects.select_for_update().get(pk=room_obj.pk)
        mine = room_obj.stroke_set.filter(author=participant, hidden=not hide)
        if only_last:
            # Прячем последний нарисованный, возвращаем последний убранный.
            order = '-id' if hide else '-state_rev'
            target = mine.order_by(order, '-id').first()
            if target is None:
                return None, room_obj.revision
            touched = [target.pk]
        else:
            touched = list(mine.values_list('pk', flat=True))
            if not touched:
                return None, room_obj.revision
        revision = room_obj.revision + 1
        Stroke.objects.filter(pk__in=touched).update(hidden=hide, state_rev=revision)
        Room.objects.filter(pk=room_obj.pk).update(revision=revision, last_active_at=timezone.now())
    if target is not None:
        target.hidden, target.state_rev = hide, revision
        notify_change(room_obj.code, revision, target)
    else:
        # «Убрать моё» снимает с холста сразу всё: перечислять это словом было бы
        # дороже, чем один раз сходить за изменениями.
        notify(room_obj.code, revision)
    return touched, revision


@require_POST
def undo(request, code):
    """Убирает последний собственный штрих: чужие рисунки остаются нетронутыми."""
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    touched, revision = switch(obj, participant, hide=True, only_last=True)
    if touched is None:
        return JsonResponse({'error': 'Отменять нечего.', 'rev': revision}, status=404)
    return JsonResponse({'hidden': touched, 'rev': revision})


@require_POST
def redo(request, code):
    """Возвращает последний убранный собственный штрих."""
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    touched, revision = switch(obj, participant, hide=False, only_last=True)
    if touched is None:
        return JsonResponse({'error': 'Возвращать нечего.', 'rev': revision}, status=404)
    changes = list(obj.stroke_set.filter(pk__in=touched).values(
        'id', 'client_id', 'data', 'layer', 'hidden'))
    return JsonResponse({'shown': touched, 'rev': revision, 'changes': changes})


@require_POST
def clear_mine(request, code):
    """Убирает с холста все штрихи участника разом."""
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    touched, revision = switch(obj, participant, hide=True, only_last=False)
    if touched is None:
        return JsonResponse({'error': 'Твоих штрихов на холсте нет.', 'rev': revision}, status=404)
    return JsonResponse({'hidden': touched, 'rev': revision})


@require_POST
def name(request, code):
    """Имя участника видно остальным, пока он в комнате."""
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    try:
        value = json.loads(request.body).get('name', '')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректное имя.'}, status=400)
    if not isinstance(value, str):
        return JsonResponse({'error': 'Некорректное имя.'}, status=400)
    value = ' '.join(value.split())[:NAME_LIMIT]
    Participant.objects.update_or_create(room=obj, code=participant, defaults={'name': value, 'last_seen': timezone.now()})
    notify(obj.code, obj.revision)
    return JsonResponse({'name': value})


@require_POST
def rename(request, code):
    """Название комнаты общее: переименовать может любой, кто в ней рисует."""
    obj = get_object_or_404(Room, code=code)
    if joined(request, code) is None:
        return denied()
    try:
        value = json.loads(request.body).get('title', '')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректное название.'}, status=400)
    if not isinstance(value, str):
        return JsonResponse({'error': 'Некорректное название.'}, status=400)
    value = ' '.join(value.split())[:TITLE_LIMIT]
    if not value:
        return JsonResponse({'error': 'Название не может быть пустым.'}, status=400)
    Room.objects.filter(pk=obj.pk).update(title=value, last_active_at=timezone.now())
    notify(obj.code, obj.revision)
    return JsonResponse({'title': value})


@require_POST
def invite(request, code):
    """Зовёт друга в эту комнату. Приглашение он увидит у себя на странице друзей."""
    obj = get_object_or_404(Room, code=code)
    if joined(request, code) is None:
        return denied()
    if not EmailCheck.confirmed_for(request.user):
        return JsonResponse({'error': 'Войди в аккаунт и подтверди почту, чтобы звать друзей.'}, status=403)
    try:
        username = json.loads(request.body).get('username', '')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректное имя.'}, status=400)
    other = User.objects.filter(username=username).first()
    link = Friendship.between(request.user, other) if other else None
    if link is None or not link.accepted:
        return JsonResponse({'error': 'Позвать можно только того, кто уже у тебя в друзьях.'}, status=400)
    Invite.objects.update_or_create(
        to_user=other, room=obj,
        defaults={'from_user': request.user, 'created_at': timezone.now()},
    )
    return JsonResponse({'invited': other.username})


@require_POST
def add_layer(request, code):
    """Новый слой ложится поверх остальных своих."""
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    mine = obj.layer_set.filter(owner=participant)
    if mine.count() >= Layer.LIMIT:
        return JsonResponse({'error': f'Больше {Layer.LIMIT} слоёв на одного человека не даём.'}, status=409)
    try:
        title = json.loads(request.body or b'{}').get('title', '')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректное название.'}, status=400)
    title = ' '.join(str(title).split())[:40] or f'Слой {mine.count() + 1}'
    top = max((row.position for row in mine), default=-1)
    layer = Layer.objects.create(room=obj, owner=participant, title=title, position=top + 1)
    return JsonResponse({'id': layer.pk, 'rev': bump(obj)}, status=201)


@require_POST
def edit_layer(request, code, pk):
    """Переименование, показ и перестановка — только для своих слоёв."""
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    layer = own_layer(obj, participant, pk)
    if layer is None:
        return JsonResponse({'error': 'Это не твой слой.'}, status=404)
    try:
        body = json.loads(request.body or b'{}')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректные данные.'}, status=400)
    if 'title' in body:
        title = ' '.join(str(body['title']).split())[:40]
        if not title:
            return JsonResponse({'error': 'Название не может быть пустым.'}, status=400)
        Layer.objects.filter(pk=layer.pk).update(title=title)
    if 'hidden' in body:
        Layer.objects.filter(pk=layer.pk).update(hidden=bool(body['hidden']))
    move = body.get('move')
    if move in ('up', 'down'):
        # Меняемся местами с ближайшим своим соседом: чужие слои не трогаем.
        neighbours = obj.layer_set.filter(owner=participant)
        neighbour = (
            neighbours.filter(position__gt=layer.position).order_by('position', 'id').first() if move == 'up'
            else neighbours.filter(position__lt=layer.position).order_by('-position', '-id').first()
        )
        if neighbour is not None:
            Layer.objects.filter(pk=layer.pk).update(position=neighbour.position)
            Layer.objects.filter(pk=neighbour.pk).update(position=layer.position)
    return JsonResponse({'rev': bump(obj)})


@require_POST
def drop_layer(request, code, pk):
    """Убирает свой слой вместе с тем, что на нём нарисовано."""
    obj = get_object_or_404(Room, code=code)
    participant = joined(request, code)
    if participant is None:
        return denied()
    layer = own_layer(obj, participant, pk)
    if layer is None:
        return JsonResponse({'error': 'Это не твой слой.'}, status=404)
    with transaction.atomic():
        obj = Room.objects.select_for_update().get(pk=obj.pk)
        revision = obj.revision + 1
        # Штрихи не удаляем, а прячем: иначе у тех, кто уже их получил, они остались бы на холсте.
        hidden = list(obj.stroke_set.filter(layer=layer, hidden=False).values_list('pk', flat=True))
        Stroke.objects.filter(pk__in=hidden).update(hidden=True, state_rev=revision)
        Stroke.objects.filter(layer=layer).update(layer=None)
        Layer.objects.filter(pk=layer.pk).delete()
        Room.objects.filter(pk=obj.pk).update(revision=revision, last_active_at=timezone.now())
    return JsonResponse({'hidden': hidden, 'rev': revision})


@require_GET
def avatar(request, username):
    """Отдаёт картинку профиля обычным изображением: в опрос уезжает только адрес."""
    row = get_object_or_404(Avatar, user__username=username)
    try:
        head, body = row.picture.split(',', 1)
        raw = base64.b64decode(body, validate=True)
    except (ValueError, binascii.Error):
        raise Http404
    answer = HttpResponse(raw, content_type='image/png')
    # Адрес меняется вместе с картинкой, поэтому её можно держать в кеше долго.
    answer['Cache-Control'] = 'public, max-age=604800'
    return answer


logger = logging.getLogger(__name__)


@require_GET
def health(request):
    """Жив ли сайт. Базу спрашиваем тоже: без неё он открывается, но ничего не может.

    На этот ответ опирается переезд на другую базу. «Служба запущена» там не
    доказывает ничего: процесс поднимется и с недоступной базой, а узнаешь об
    этом по первой открытой странице.
    """
    try:
        with connections['default'].cursor() as cursor:
            cursor.execute('SELECT 1')
    except Exception:
        # Подробности — в журнал: в ответе им не место, туда заглядывает кто угодно.
        logger.exception('Health check could not reach the database')
        return JsonResponse({'status': 'no-database'}, status=503)
    return JsonResponse({'status': 'ok'})
