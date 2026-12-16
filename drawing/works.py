"""Галерея личных работ. Без входа работы живут в браузере, этот код — про аккаунт."""

import json
import re
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from .models import Work
from .views import valid_stroke

PREVIEW = re.compile(r'^data:image/png;base64,[A-Za-z0-9+/=]+$')


def clean_title(value):
    return ' '.join(str(value).split())[:60]


def valid_layers(value):
    """Слои личного холста: список снизу вверх, у каждого свой неповторимый номер."""
    if not isinstance(value, list) or len(value) > Work.LAYER_LIMIT:
        return False
    numbers = set()
    for layer in value:
        if not isinstance(layer, dict) or not isinstance(layer.get('hidden', False), bool):
            return False
        number = layer.get('id')
        if type(number) is not int or number < 0 or number in numbers:
            return False
        if not isinstance(layer.get('title'), str) or not clean_layer_title(layer['title']):
            return False
        numbers.add(number)
    return True


def clean_layer_title(value):
    return ' '.join(str(value).split())[:40]


def valid_picture(picture, layers):
    """Штрих лежит либо на одном из слоёв работы, либо под ними всеми."""
    numbers = {layer['id'] for layer in layers}
    if not isinstance(picture, list) or len(picture) > Work.STROKE_LIMIT:
        return False
    for stroke in picture:
        if not valid_stroke(stroke):
            return False
        where = stroke.get('layer')
        if where is not None and where not in numbers:
            return False
    return True


def valid_preview(value):
    return isinstance(value, str) and len(value) <= Work.PREVIEW_LIMIT and PREVIEW.fullmatch(value) is not None


def side(value):
    """Сторона холста в разумных пределах: слишком мелкое не нарисуешь, слишком крупное не утащишь."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if Work.MIN_SIDE <= number <= Work.MAX_SIDE else None


def card(work):
    """Карточка для галереи: без штрихов, иначе список тянул бы все рисунки целиком."""
    return {
        'id': work.pk,
        'title': work.title,
        'preview': work.preview,
        'width': work.width,
        'height': work.height,
        'updated': work.updated_at.isoformat(timespec='seconds'),
    }


@require_GET
def gallery(request):
    return render(request, 'works.html')


@require_http_methods(['GET', 'POST'])
@login_required
def works(request):
    if request.method == 'GET':
        return JsonResponse({'works': [card(work) for work in request.user.works.all()[:Work.LIMIT]]})
    if request.user.works.count() >= Work.LIMIT:
        return JsonResponse({'error': f'Больше {Work.LIMIT} работ не храним. Удали лишние.'}, status=409)
    try:
        body = json.loads(request.body or b'{}')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректные данные.'}, status=400)
    width = side(body.get('width', 1200))
    height = side(body.get('height', 800))
    if width is None or height is None:
        return JsonResponse({'error': f'Сторона холста — от {Work.MIN_SIDE} до {Work.MAX_SIDE} точек.'}, status=400)
    work = Work.objects.create(
        owner=request.user, title=clean_title(body.get('title', '')) or 'Без названия',
        width=width, height=height,
    )
    return JsonResponse(card(work), status=201)


@login_required
@require_http_methods(['GET', 'POST'])
def work(request, pk):
    row = get_object_or_404(Work, pk=pk, owner=request.user)
    if request.method == 'GET':
        return JsonResponse({**card(row), 'picture': row.picture, 'layers': row.layers})
    try:
        body = json.loads(request.body or b'{}')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректные данные.'}, status=400)
    fields = {'updated_at': timezone.now()}
    if 'title' in body:
        title = clean_title(body['title'])
        if not title:
            return JsonResponse({'error': 'Название не может быть пустым.'}, status=400)
        fields['title'] = title
    # Слои и штрихи связаны номерами, поэтому приезжают и проверяются вместе.
    layers = body['layers'] if 'layers' in body else row.layers
    if 'layers' in body:
        if not valid_layers(layers):
            return JsonResponse({'error': 'Слои не приняты.'}, status=400)
        fields['layers'] = [
            {'id': layer['id'], 'title': clean_layer_title(layer['title']), 'hidden': bool(layer.get('hidden', False))}
            for layer in layers
        ]
    if 'picture' in body:
        if not valid_picture(body['picture'], fields.get('layers', layers)):
            return JsonResponse({'error': 'Рисунок не принят.'}, status=400)
        fields['picture'] = body['picture']
    if 'preview' in body:
        if not valid_preview(body['preview']):
            return JsonResponse({'error': 'Картинка предпросмотра не принята.'}, status=400)
        fields['preview'] = body['preview']
    Work.objects.filter(pk=row.pk).update(**fields)
    row.refresh_from_db()
    return JsonResponse(card(row))


@login_required
@require_POST
def drop_work(request, pk):
    get_object_or_404(Work, pk=pk, owner=request.user).delete()
    return JsonResponse({'removed': pk})
