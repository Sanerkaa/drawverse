"""Мастерская кистей: рецепт, штрих с ним и сама кисть в аккаунте."""

import json
import re
from pathlib import Path
from uuid import uuid4
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from .models import Brush, Entry, Game, Room, Stroke, Work
from .views import RECIPE, TIPS, valid_recipe, valid_stroke

GOOD = {'tip': 'round', 'size': 1, 'passes': 2, 'shake': 0.3, 'grain': 0, 'fade': 0.5, 'angle': 135}


class RecipeTests(SimpleTestCase):
    """Рецепт — это числа в пределах, и только они."""

    def test_a_whole_recipe_is_taken(self):
        self.assertTrue(valid_recipe(GOOD))
        self.assertTrue(valid_recipe(dict(GOOD, tip='flat', angle=0)))

    def test_stamp_mask_and_controls_are_validated(self):
        import base64
        stamp = dict(GOOD, stamp=base64.b64encode(bytes([255])*1024).decode(), spacing=1.2, scatter=0.5, count=3, rotation=90)
        self.assertTrue(valid_recipe(stamp))
        self.assertTrue(valid_stroke({'brush':'custom','recipe':stamp,'color':'#112233','width':10,'points':[[0.2,0.3]]}))
        for change in [{'stamp':'https://example.com/image.png'}, {'stamp':'A'*200000}, {'spacing':0}, {'count':1.5}, {'count':True}, {'scatter':3}, {'rotation':float('nan')}]:
            self.assertFalse(valid_recipe(dict(stamp, **change)))
        self.assertFalse(valid_recipe(dict(GOOD, spacing=1)))

    def test_a_number_out_of_its_bounds_is_refused(self):
        for name, (low, high) in RECIPE.items():
            self.assertFalse(valid_recipe(dict(GOOD, **{name: high + 1})), name)
            self.assertFalse(valid_recipe(dict(GOOD, **{name: low - 1})), name)

    def test_a_missing_number_is_refused(self):
        """Рецепт всегда собирает страница, и собирает целиком."""
        for name in RECIPE:
            self.assertFalse(valid_recipe({k: v for k, v in GOOD.items() if k != name}), name)

    def test_anything_beyond_the_recipe_is_refused(self):
        """Рецепт едет в каждом штрихе и ложится в базу: места для чужого в нём нет."""
        self.assertFalse(valid_recipe(dict(GOOD, script='<img onerror=1>')))

    def test_a_tip_nobody_can_draw_is_refused(self):
        self.assertFalse(valid_recipe(dict(GOOD, tip='треугольный')))
        self.assertFalse(valid_recipe(dict(GOOD, tip=None)))

    def test_nonsense_instead_of_a_recipe_is_refused(self):
        for junk in (None, [], 'кисть', 7, {}):
            self.assertFalse(valid_recipe(junk))

    def test_true_is_not_a_number(self):
        """bool в Python — это int, и без присмотра True прошёл бы за единицу."""
        self.assertFalse(valid_recipe(dict(GOOD, passes=True)))


class RecipeLimitsTests(SimpleTestCase):
    """Пределы рецепта записаны дважды — на сервере и в paint.js.

    Разойдись они, и мастерская собирала бы кисть, которую сервер потом не
    примет: человек нарисовал бы ею, а штрих не сохранился.
    """

    def setUp(self):
        self.js = (Path(__file__).resolve().parent.parent / 'static' / 'js' / 'paint.js').read_text(encoding='utf-8')

    def test_the_numbers_are_the_same_on_both_sides(self):
        block = self.js.split('const RECIPE = {', 1)[1].split('};', 1)[0]
        there = {name: (float(low), float(high))
                 for name, low, high in re.findall(r'(\w+): \[(-?[\d.]+), (-?[\d.]+),', block)}
        self.assertEqual(there, {name: (float(low), float(high)) for name, (low, high) in RECIPE.items()})

    def test_the_tips_are_the_same_on_both_sides(self):
        tips = self.js.split('const TIPS = [', 1)[1].split(']', 1)[0]
        self.assertEqual(set(re.findall(r"'(\w+)'", tips)), TIPS)


class OwnBrushStrokeTests(TestCase):
    """Штрих своей кистью: на холсте — да, в игре — нет."""

    def setUp(self):
        cache.clear()
        self.room = Room.objects.create()
        self.client.get(reverse('room', args=[self.room.code]))

    def draw(self, data):
        return self.client.post(reverse('strokes', args=[self.room.code]),
                                {'client_id': str(uuid4()), 'data': data}, content_type='application/json')

    def stroke(self, **extra):
        return dict({'color': '#3e5ec6', 'width': 8, 'points': [[0.2, 0.2], [0.6, 0.5]]}, **extra)

    def test_the_canvas_takes_it_and_keeps_the_recipe(self):
        """Рецепт едет в самом штрихе — иначе сосед нарисовал бы простую линию."""
        answer = self.draw(self.stroke(brush='custom', recipe=GOOD))
        self.assertEqual(answer.status_code, 201)
        self.assertEqual(Stroke.objects.get().data['recipe'], GOOD)

    def test_a_recipe_the_canvas_cannot_draw_is_refused(self):
        self.assertEqual(self.draw(self.stroke(brush='custom', recipe=dict(GOOD, size=40))).status_code, 400)
        self.assertEqual(Stroke.objects.count(), 0)

    def test_the_brush_without_its_recipe_is_refused(self):
        """Имени мало: рисовать по нему нечего, а «custom» в списке кистей нет."""
        self.assertEqual(self.draw(self.stroke(brush='custom')).status_code, 400)

    def test_a_recipe_without_the_brush_is_refused(self):
        """Такой рецепт никто не нарисует — он бы просто лежал в базе."""
        self.assertEqual(self.draw(self.stroke(recipe=GOOD)).status_code, 400)

    def test_the_game_does_not_take_it(self):
        """В игре набор кистей у всех общий: своя там рисовала бы то, чего у соседа нет."""
        self.assertFalse(valid_stroke(self.stroke(brush='custom', recipe=GOOD), custom_brush=False))

    def test_the_game_refuses_a_handed_in_drawing_with_one(self):
        people = {}
        for name in ['Аня', 'Петя']:
            client = Client()
            client.get(reverse('room', args=[self.room.code]))
            client.post(reverse('game_join', args=[self.room.code]), {'name': name}, content_type='application/json')
            people[name] = client
        people['Аня'].post(reverse('game_start', args=[self.room.code]))
        for client in people.values():
            client.post(reverse('game_hand_in', args=[self.room.code]), {'text': 'фраза'}, content_type='application/json')
        self.assertEqual(Game.objects.get().state, 'drawing')
        answer = people['Аня'].post(reverse('game_hand_in', args=[self.room.code]),
                                    {'picture': [self.stroke(brush='custom', recipe=GOOD)]},
                                    content_type='application/json')
        self.assertEqual(answer.status_code, 400)
        self.assertEqual(Entry.objects.exclude(picture=None).count(), 0)


class WorkshopTests(TestCase):
    """Сама мастерская: собрать, сохранить, удалить."""

    def setUp(self):
        cache.clear()
        self.anya = User.objects.create_user('anya', 'anya@example.ru', 'karakuli-2026')
        self.client.force_login(self.anya)

    def keep(self, title='Моя кисть', recipe=None, client=None):
        return (client or self.client).post(reverse('keep_brush'),
                                            {'title': title, 'recipe': GOOD if recipe is None else recipe},
                                            content_type='application/json')

    def test_the_page_opens_without_an_account_and_offers_to_sign_in(self):
        """Покрутить ползунки можно и без входа — сохранять негде, а пробовать есть где."""
        page = Client().get(reverse('brushes'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'нужен аккаунт')

    def test_saving_needs_an_account(self):
        answer = self.keep(client=Client())
        self.assertEqual(answer.status_code, 302)
        self.assertIn(reverse('login'), answer['Location'])
        self.assertEqual(Brush.objects.count(), 0)

    def test_a_brush_is_kept(self):
        answer = self.keep()
        self.assertEqual(answer.status_code, 201)
        row = Brush.objects.get()
        self.assertEqual((row.owner, row.title, row.recipe), (self.anya, 'Моя кисть', GOOD))
        self.assertEqual(answer.json()['id'], row.pk)

    def test_the_same_name_changes_the_same_brush(self):
        """Имя — то, чем кисть выбирают в списке: двух одинаковых там быть не должно."""
        self.keep()
        answer = self.keep(recipe=dict(GOOD, grain=1))
        self.assertEqual(answer.status_code, 200)
        self.assertFalse(answer.json()['made'])
        self.assertEqual(Brush.objects.count(), 1)
        self.assertEqual(Brush.objects.get().recipe['grain'], 1)

    def test_a_nameless_brush_is_refused(self):
        self.assertEqual(self.keep(title='   ').status_code, 400)
        self.assertEqual(Brush.objects.count(), 0)

    def test_a_recipe_that_cannot_be_drawn_is_refused(self):
        self.assertEqual(self.keep(recipe=dict(GOOD, fade=0)).status_code, 400)
        self.assertEqual(Brush.objects.count(), 0)

    def test_there_is_a_ceiling(self):
        for number in range(Brush.LIMIT):
            self.assertEqual(self.keep(title=f'Кисть {number}').status_code, 201)
        crowded = self.keep(title='Лишняя')
        self.assertEqual(crowded.status_code, 409)
        self.assertEqual(Brush.objects.count(), Brush.LIMIT)
        # Место занято, но своя кисть при этом должна остаться изменяемой.
        self.assertEqual(self.keep(title='Кисть 0', recipe=dict(GOOD, grain=1)).status_code, 200)

    def test_a_brush_is_dropped(self):
        row = Brush.objects.create(owner=self.anya, title='Моя кисть', recipe=GOOD)
        self.assertEqual(self.client.post(reverse('drop_brush', args=[row.pk])).status_code, 200)
        self.assertEqual(Brush.objects.count(), 0)

    def test_somebody_elses_brush_is_not_yours_to_drop(self):
        petya = User.objects.create_user('petya', 'petya@example.ru', 'karakuli-2026')
        row = Brush.objects.create(owner=petya, title='Чужая', recipe=GOOD)
        self.assertEqual(self.client.post(reverse('drop_brush', args=[row.pk])).status_code, 404)
        self.assertEqual(Brush.objects.count(), 1)


class BrushesOnTheCanvasTests(TestCase):
    """Кисть видна там, где ею рисуют, и не видна там, где нельзя."""

    def setUp(self):
        cache.clear()
        self.anya = User.objects.create_user('anya', 'anya@example.ru', 'karakuli-2026')
        self.brush = Brush.objects.create(owner=self.anya, title='Сухая-2', recipe=GOOD)
        self.room = Room.objects.create()
        self.client.force_login(self.anya)

    def test_the_solo_canvas_offers_it(self):
        page = self.client.get(reverse('solo'))
        self.assertContains(page, f'value="custom:{self.brush.pk}"')
        self.assertContains(page, 'Сухая-2')
        self.assertContains(page, 'Мои кисти')

    def test_the_room_offers_it_with_the_recipe(self):
        """Рецепт нужен самой странице: по нему она и собирает штрих."""
        page = self.client.get(reverse('room', args=[self.room.code]))
        self.assertContains(page, f'value="custom:{self.brush.pk}"')
        self.assertContains(page, 'my-brushes')
        carried = json.loads(page.content.decode().split('id="my-brushes"', 1)[1].split('>', 1)[1].split('</script>', 1)[0])
        self.assertEqual(carried, [{'id': self.brush.pk, 'title': 'Сухая-2', 'recipe': GOOD}])

    def test_the_game_does_not_offer_it(self):
        page = self.client.get(reverse('play', args=[self.room.code]))
        self.assertNotContains(page, f'value="custom:{self.brush.pk}"')
        self.assertNotContains(page, 'Сухая-2')

    def test_a_stranger_sees_only_the_ready_made_ones(self):
        guest = Client()
        page = guest.get(reverse('room', args=[self.room.code]))
        self.assertNotContains(page, 'Сухая-2')
        self.assertContains(page, 'Распылитель')


class GameKeepsToItsBrushesTests(SimpleTestCase):
    """Игра не должна обзавестись своими кистями по недосмотру.

    Список кистей в игре общий на всех, и своя там нарисовала бы то, чего у
    соседа нет. Сервер это отвергает, но если страница начнёт их предлагать,
    человек узнает об отказе, уже потеряв ход.
    """

    def test_the_game_script_knows_nothing_about_them(self):
        js = (Path(__file__).resolve().parent.parent / 'static' / 'js' / 'game.js').read_text(encoding='utf-8')
        body = re.sub(r'(?m)^\s*//.*$', '', js)
        for word in ('CUSTOM', 'recipe', 'my-brushes'):
            self.assertNotIn(word, body, f'игра не должна знать про «{word}»')


class DrawnStaysDrawnTests(TestCase):
    """Нарисованное своей кистью живёт своей жизнью.

    Рецепт лежит в самом штрихе, поэтому и работа в галерее, и штрих в комнате
    остаются целыми, даже когда саму кисть удалили. Иначе удаление кисти
    незаметно портило бы старые рисунки.
    """

    def setUp(self):
        cache.clear()
        self.anya = User.objects.create_user('anya', 'anya@example.ru', 'karakuli-2026')
        self.client.force_login(self.anya)

    def stroke(self):
        return {'color': '#3e5ec6', 'width': 8, 'brush': 'custom', 'recipe': GOOD,
                'points': [[0.2, 0.2], [0.6, 0.5]]}

    def test_a_work_keeps_the_recipe(self):
        work = Work.objects.create(owner=self.anya, title='Проба')
        answer = self.client.post(reverse('work', args=[work.pk]),
                                  {'picture': [self.stroke()]}, content_type='application/json')
        self.assertEqual(answer.status_code, 200)
        work.refresh_from_db()
        self.assertEqual(work.picture[0]['recipe'], GOOD)

    def test_the_stroke_outlives_the_brush(self):
        brush = Brush.objects.create(owner=self.anya, title='Перо-30', recipe=GOOD)
        room = Room.objects.create()
        self.client.get(reverse('room', args=[room.code]))
        self.client.post(reverse('strokes', args=[room.code]),
                         {'client_id': str(uuid4()), 'data': self.stroke()}, content_type='application/json')
        self.client.post(reverse('drop_brush', args=[brush.pk]))
        self.assertEqual(Brush.objects.count(), 0)
        kept = Stroke.objects.get()
        self.assertEqual(kept.data['recipe'], GOOD)
        # И новый такой же штрих сервер по-прежнему примет: кисть ему не нужна.
        self.assertTrue(valid_stroke(kept.data))
