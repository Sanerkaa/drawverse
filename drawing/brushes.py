"""Мастерская кистей. Своя кисть — это набор чисел, а не картинка.

Числа едут в каждом штрихе, поэтому сосед по комнате рисует чужой след, ничего
о самой кисти не зная. Здесь она лежит только затем, чтобы найтись завтра и с
другого устройства, — а это уже про аккаунт.
"""

import json
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from .models import Brush
from .views import my_brushes, valid_recipe


def clean_title(value):
    return ' '.join(str(value).split())[:Brush.TITLE_LIMIT]


@require_GET
def workshop(request):
    """Страница открыта всем: покрутить ползунки можно и без аккаунта.

    Сохранять — нет: кисть должна где-то жить, а без аккаунта такого места нет.
    """
    return render(request, 'brushes.html', {'mine': my_brushes(request), 'limit': Brush.LIMIT})


@login_required
@require_POST
def keep(request):
    """Сохраняет кисть.

    Имя занято — меняется та же кисть, а не заводится вторая: имя и есть то,
    чем её выбирают в списке, и двух одинаковых там быть не должно.
    """
    try:
        body = json.loads(request.body or b'{}')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректные данные.'}, status=400)
    title = clean_title(body.get('title', ''))
    recipe = body.get('recipe')
    if not title:
        return JsonResponse({'error': 'Назови кисть — по имени её и выбирают.'}, status=400)
    if not valid_recipe(recipe):
        return JsonResponse({'error': 'Кисть не собралась: проверь ползунки.'}, status=400)
    mine = Brush.objects.filter(owner=request.user)
    if not mine.filter(title=title).exists() and mine.count() >= Brush.LIMIT:
        return JsonResponse({'error': f'Больше {Brush.LIMIT} кистей не держим — удали ненужную.'}, status=409)
    try:
        row, made = Brush.objects.update_or_create(
            owner=request.user, title=title,
            defaults={'recipe': recipe, 'updated_at': timezone.now()})
    except IntegrityError:
        return JsonResponse({'error': 'Кисть с таким именем только что появилась — обнови страницу.'}, status=409)
    return JsonResponse({'id': row.pk, 'title': row.title, 'recipe': row.recipe, 'made': made},
                        status=201 if made else 200)


@login_required
@require_POST
def drop(request, pk):
    get_object_or_404(Brush, pk=pk, owner=request.user).delete()
    return JsonResponse({'dropped': pk})
