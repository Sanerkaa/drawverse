import io
import json
import re
import os
import tempfile
import urllib.error
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4
from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core import mail
from django.core.management import call_command
from django.core.mail import EmailMessage
from django.test import Client, TestCase, override_settings
from config.env import load
from drawing.mail import ResendBackend, UnisenderBackend
from django.urls import reverse
from django.utils import timezone
from .models import Avatar, EmailCheck, Entry, Friendship, Game, Invite, Layer, Participant, Player, Room, Stroke, Visit, Work
from .signin import EmailOrUsername
from .views import BRUSH_LIST


class DrawingTests(TestCase):
    def setUp(self):
        self.room = Room.objects.create(title='Друзья')
        self.url = reverse('strokes', args=[self.room.code])
        self.undo_url = reverse('undo', args=[self.room.code])
        self.redo_url = reverse('redo', args=[self.room.code])
        self.clear_url = reverse('clear_mine', args=[self.room.code])
        self.name_url = reverse('name', args=[self.room.code])
        self.title_url = reverse('rename', args=[self.room.code])
        self.payload = {'client_id': str(uuid4()), 'data': {'color': '#5350b9', 'width': 6, 'points': [[0.2, 0.3], [0.5, 0.6]]}}

    def join(self, client=None):
        (client or self.client).get(reverse('room', args=[self.room.code]))

    def post(self, payload=None, client=None):
        return (client or self.client).post(self.url, payload or self.payload, content_type='application/json')

    def another_stroke(self, client=None):
        return self.post({'client_id': str(uuid4()), 'data': self.payload['data']}, client)

    def test_pages_render(self):
        for url in ['/', '/solo/', reverse('room', args=[self.room.code])]:
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_room_creation_redirect(self):
        response = self.client.post('/rooms/create/', {'title': 'Моя комната'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Room.objects.filter(title='Моя комната').exists())

    def test_a_second_click_lands_in_the_room_the_first_one_made(self):
        """Двойной щелчок по кнопке — одна комната, а не две и не отказ.

        Отказом он и был: форму отправляет сам браузер, читать ответ некому, и
        человек видел на весь экран строку JSON со сбежавшими кодами букв.
        """
        first = self.client.post('/rooms/create/', {'title': 'Моя комната'})
        again = self.client.post('/rooms/create/', {'title': 'Моя комната'})
        self.assertEqual(again.status_code, 302)
        self.assertEqual(again['Location'], first['Location'])
        self.assertEqual(Room.objects.filter(title='Моя комната').count(), 1)

    def test_the_game_right_after_the_room_opens_that_room(self):
        """Игра живёт в той же комнате — заводить под неё вторую незачем."""
        first = self.client.post('/rooms/create/', {'title': 'Моя комната'})
        code = first['Location'].strip('/').split('/')[-1]
        game = self.client.post('/rooms/create/', {'next': 'play'})
        self.assertEqual(game['Location'], reverse('play', args=[code]))
        self.assertEqual(Room.objects.filter(title='Моя комната').count(), 1)

    def test_after_the_pause_the_button_makes_a_new_one(self):
        self.client.post('/rooms/create/', {'title': 'Первая'})
        session = self.client.session
        session['room_created'] = timezone.now().timestamp() - 60
        session.save()
        self.client.post('/rooms/create/', {'title': 'Вторая'})
        self.assertTrue(Room.objects.filter(title='Вторая').exists())

    def test_join_required(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.client.post(self.undo_url).status_code, 403)

    def test_two_clients_see_shared_strokes(self):
        self.join()
        second = Client()
        self.join(second)
        self.assertEqual(self.post().status_code, 201)
        rows = second.get(self.url).json()['strokes']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['data'], self.payload['data'])
        self.assertEqual(second.get(self.url, {'after': rows[0]['id']}).json()['strokes'], [])

    def test_retry_does_not_duplicate(self):
        self.join()
        self.post()
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(Stroke.objects.count(), 1)

    def test_invalid_payloads(self):
        self.join()
        for data in [None, [], {'color': 'red', 'width': 6, 'points': [[0, 0]]}, {'color': '#123456', 'width': 0, 'points': [[0, 0]]}, {'color': '#123456', 'width': 6, 'points': [[2, 0]]}, {'color': '#123456', 'width': 6, 'points': [[float('nan'), 0]]}]:
            with self.subTest(data=data):
                self.assertEqual(self.post({'client_id': str(uuid4()), 'data': data}).status_code, 400)
        self.assertEqual(Stroke.objects.count(), 0)

    def test_room_isolation(self):
        self.join()
        self.post()
        another = Room.objects.create()
        self.client.get(reverse('room', args=[another.code]))
        self.assertEqual(self.client.get(reverse('strokes', args=[another.code])).json()['strokes'], [])

    def test_csrf_protection(self):
        browser = Client(enforce_csrf_checks=True)
        self.join(browser)
        self.assertEqual(self.post(client=browser).status_code, 403)
        token = browser.cookies['csrftoken'].value
        result = browser.post(self.url, self.payload, content_type='application/json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(result.status_code, 201)

    def test_invalid_cursor(self):
        self.join()
        self.assertEqual(self.client.get(self.url, {'after': 'nope'}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {'after': '-1'}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {'rev': '-1'}).status_code, 400)

    def test_undo_removes_own_last_stroke(self):
        self.join()
        first = self.post().json()['id']
        second = self.another_stroke().json()['id']
        answer = self.client.post(self.undo_url)
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json()['hidden'], [second])
        rows = self.client.get(self.url).json()
        self.assertEqual([row['id'] for row in rows['strokes']], [first])
        self.assertEqual([c['id'] for c in rows['changes']], [second])
        self.assertEqual(rows['rev'], answer.json()['rev'])

    def test_undo_reaches_other_participants(self):
        self.join()
        stroke = self.post().json()['id']
        second = Client()
        self.join(second)
        seen = second.get(self.url).json()
        self.assertEqual([row['id'] for row in seen['strokes']], [stroke])
        self.client.post(self.undo_url)
        update = second.get(self.url, {'after': stroke, 'rev': seen['rev']}).json()
        self.assertEqual([(c['id'], c['hidden']) for c in update['changes']], [(stroke, True)])
        self.assertEqual(second.get(self.url, {'after': stroke, 'rev': update['rev']}).json()['changes'], [])

    def test_undo_spares_strokes_of_others(self):
        self.join()
        mine = self.post().json()['id']
        neighbour = Client()
        self.join(neighbour)
        self.assertEqual(neighbour.post(self.undo_url).status_code, 404)
        self.assertEqual([row['id'] for row in neighbour.get(self.url).json()['strokes']], [mine])
        theirs = self.another_stroke(neighbour).json()['id']
        self.assertEqual(neighbour.post(self.undo_url).json()['hidden'], [theirs])
        self.assertEqual(self.client.post(self.undo_url).json()['hidden'], [mine])

    def test_undo_keeps_room_usable(self):
        self.join()
        self.post()
        self.client.post(self.undo_url)
        fresh = self.another_stroke()
        self.assertEqual(fresh.status_code, 201)
        self.assertEqual([row['id'] for row in self.client.get(self.url).json()['strokes']], [fresh.json()['id']])

    def test_stroke_keeps_author(self):
        self.join()
        self.post()
        self.assertIsNotNone(Stroke.objects.get().author)

    def test_online_count(self):
        self.join()
        self.assertEqual(self.client.get(self.url).json()['online'], 1)
        second = Client()
        self.join(second)
        second.get(self.url)
        self.assertEqual(self.client.get(self.url).json()['online'], 2)
        Participant.objects.update(last_seen=timezone.now() - timedelta(minutes=5))
        self.assertEqual(self.client.get(self.url).json()['online'], 1)

    def test_presence_write_is_throttled(self):
        self.join()
        self.client.get(self.url)
        marked = Participant.objects.get().last_seen
        self.client.get(self.url)
        self.assertEqual(Participant.objects.get().last_seen, marked)
        Participant.objects.update(last_seen=timezone.now() - timedelta(seconds=10))
        self.client.get(self.url)
        self.assertGreater(Participant.objects.get().last_seen, marked)

    def test_up_to_date_client_gets_no_changes(self):
        self.join()
        self.post()
        answer = self.client.post(self.undo_url).json()
        self.assertEqual(self.client.get(self.url, {'rev': answer['rev']}).json()['changes'], [])


    def test_redo_brings_the_stroke_back(self):
        self.join()
        stroke = self.post().json()['id']
        self.client.post(self.undo_url)
        answer = self.client.post(self.redo_url)
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json()['shown'], [stroke])
        rows = self.client.get(self.url).json()
        self.assertEqual([row['id'] for row in rows['strokes']], [stroke])
        self.assertEqual(self.client.post(self.redo_url).status_code, 404)

    def test_redo_returns_the_last_removed_stroke(self):
        self.join()
        first = self.post().json()['id']
        second = self.another_stroke().json()['id']
        self.client.post(self.undo_url)
        self.client.post(self.undo_url)
        self.assertEqual(self.client.post(self.redo_url).json()['shown'], [first])
        self.assertEqual(self.client.post(self.redo_url).json()['shown'], [second])

    def test_revealed_stroke_reaches_others_with_data(self):
        self.join()
        stroke = self.post().json()['id']
        second = Client()
        self.join(second)
        seen = second.get(self.url).json()
        self.client.post(self.undo_url)
        self.client.post(self.redo_url)
        update = second.get(self.url, {'after': stroke, 'rev': seen['rev']}).json()
        back = [c for c in update['changes'] if not c['hidden']]
        self.assertEqual([c['id'] for c in back], [stroke])
        self.assertEqual(back[0]['data'], self.payload['data'])

    def test_clear_removes_only_my_strokes(self):
        self.join()
        mine = [self.post().json()['id'], self.another_stroke().json()['id']]
        neighbour = Client()
        self.join(neighbour)
        theirs = self.another_stroke(neighbour).json()['id']
        answer = self.client.post(self.clear_url)
        self.assertEqual(sorted(answer.json()['hidden']), sorted(mine))
        self.assertEqual([row['id'] for row in neighbour.get(self.url).json()['strokes']], [theirs])
        self.assertEqual(self.client.post(self.clear_url).status_code, 404)

    def test_cleared_strokes_come_back_one_by_one(self):
        self.join()
        first = self.post().json()['id']
        second = self.another_stroke().json()['id']
        self.client.post(self.clear_url)
        # Оба убраны одной ревизией, поэтому возврат идёт от свежего к старому.
        self.assertEqual(self.client.post(self.redo_url).json()['shown'], [second])
        self.assertEqual(self.client.post(self.redo_url).json()['shown'], [first])

    def test_names_are_visible_to_others(self):
        self.join()
        self.assertEqual(self.client.post(self.name_url, {'name': '  Аня  '}, content_type='application/json').json()['name'], 'Аня')
        second = Client()
        self.join(second)
        second.get(self.url)
        self.assertEqual(self.client.get(self.url).json()['names'], ['Аня'])

    def test_name_is_trimmed_and_optional(self):
        self.join()
        long_name = 'о' * 40
        self.assertEqual(len(self.client.post(self.name_url, {'name': long_name}, content_type='application/json').json()['name']), 24)
        self.assertEqual(self.client.post(self.name_url, {'name': ''}, content_type='application/json').json()['name'], '')
        self.assertEqual(self.client.get(self.url).json()['names'], [])
        self.assertEqual(self.client.post(self.name_url, {'name': 5}, content_type='application/json').status_code, 400)

    def test_room_can_be_renamed(self):
        self.join()
        answer = self.client.post(self.title_url, {'title': '  Ночные каракули '}, content_type='application/json')
        self.assertEqual(answer.json()['title'], 'Ночные каракули')
        self.assertEqual(self.client.get(self.url).json()['title'], 'Ночные каракули')
        self.assertEqual(self.client.post(self.title_url, {'title': '   '}, content_type='application/json').status_code, 400)
        self.room.refresh_from_db()
        self.assertEqual(self.room.title, 'Ночные каракули')

    def test_actions_need_the_room(self):
        for url in [self.redo_url, self.clear_url, self.name_url, self.title_url]:
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, {}, content_type='application/json').status_code, 403)


class PurgeRoomsTests(TestCase):
    def test_old_rooms_and_participants_disappear(self):
        old = Room.objects.create(title='Забытая')
        fresh = Room.objects.create(title='Свежая')
        Stroke.objects.create(room=old, client_id=uuid4(), data={'points': []})
        Participant.objects.create(room=fresh, code=uuid4())
        Room.objects.filter(pk=old.pk).update(last_active_at=timezone.now() - timedelta(days=40))
        Participant.objects.update(last_seen=timezone.now() - timedelta(days=3))
        out = StringIO()
        call_command('purge_rooms', '--days', '30', stdout=out)
        self.assertEqual(list(Room.objects.values_list('title', flat=True)), ['Свежая'])
        self.assertEqual(Stroke.objects.count(), 0)
        self.assertEqual(Participant.objects.count(), 0)
        self.assertIn('Удалено комнат', out.getvalue())

    def test_mailtest_command_reports_the_outcome(self):
        out = StringIO()
        call_command('mailtest', 'anya@example.ru', stdout=out)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Письмо принято сервером', out.getvalue())

    def test_confirm_link_command_gives_a_working_link(self):
        # Пока письма не уходят наружу, ссылку выдают руками — и она должна работать.
        person = User.objects.create_user('petya', email='petya@example.ru', password='karakuli-2026')
        out = StringIO()
        call_command('confirm_link', 'petya', '--site', 'http://testserver', stdout=out)
        link = out.getvalue().strip()
        self.assertEqual(self.client.get(link).status_code, 200)
        self.assertTrue(EmailCheck.objects.get(user=person).confirmed)
        out = StringIO()
        call_command('confirm_link', 'petya', stdout=out)
        self.assertIn('уже подтверждена', out.getvalue())

    def test_refuses_short_lifetime(self):
        Room.objects.create()
        errors = StringIO()
        call_command('purge_rooms', '--days', '0', stderr=errors)
        self.assertEqual(Room.objects.count(), 1)
        self.assertIn('не меньше одного дня', errors.getvalue())


class AccountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.password = 'karakuli-2026'

    def register(self, username='anya', client=None, email=None):
        return (client or self.client).post('/accounts/register/', {
            'username': username, 'email': email or f'{username}@example.ru',
            'password1': self.password, 'password2': self.password,
        })

    def test_auth_pages_carry_the_watching_crowd(self):
        # Мимика живёт в CSS, но без разметки и скрипта её неоткуда взять.
        for url in [reverse('login'), reverse('register')]:
            page = self.client.get(url)
            self.assertContains(page, 'auth-art')
            self.assertContains(page, 'js/faces.js')

    def test_registration_signs_in(self):
        self.assertEqual(self.register().status_code, 302)
        self.assertTrue(User.objects.filter(username='anya').exists())
        self.assertEqual(self.client.get('/friends/').status_code, 200)

    def test_password_is_hashed(self):
        self.register()
        stored = User.objects.get(username='anya').password
        self.assertNotIn(self.password, stored)
        self.assertTrue(stored.startswith('pbkdf2_'))

    def test_weak_passwords_rejected(self):
        for password in ['12345678', 'password']:
            with self.subTest(password=password):
                answer = self.client.post('/accounts/register/', {'username': 'petya', 'email': 'petya@example.ru', 'password1': password, 'password2': password})
                self.assertEqual(answer.status_code, 200)
        self.assertFalse(User.objects.filter(username='petya').exists())

    def test_login_and_logout(self):
        self.register()
        self.client.post('/accounts/logout/')
        self.assertEqual(self.client.get('/friends/').status_code, 302)
        self.assertEqual(self.client.post('/accounts/login/', {'username': 'anya', 'password': self.password}).status_code, 302)
        self.assertEqual(self.client.get('/friends/').status_code, 200)

    def test_bruteforce_is_slowed_down(self):
        self.register()
        self.client.post('/accounts/logout/')
        for _ in range(10):
            self.client.post('/accounts/login/', {'username': 'anya', 'password': 'wrong-one'})
        blocked = self.client.post('/accounts/login/', {'username': 'anya', 'password': self.password})
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(self.client.get('/friends/').status_code, 302)

    def test_drawing_still_works_without_account(self):
        room = Room.objects.create()
        self.client.get(reverse('room', args=[room.code]))
        answer = self.client.post(reverse('strokes', args=[room.code]), {
            'client_id': str(uuid4()), 'data': {'color': '#5350b9', 'width': 6, 'points': [[0.1, 0.1]]},
        }, content_type='application/json')
        self.assertEqual(answer.status_code, 201)

    def test_account_name_reaches_the_room(self):
        # У вошедшего имя берётся из аккаунта, поэтому поля «как тебя звать» нет:
        # страница отдаёт имя скрипту, а тот сразу показывает его остальным.
        self.register()
        room = Room.objects.create()
        page = self.client.get(reverse('room', args=[room.code]))
        self.assertContains(page, 'data-account="anya"')
        self.assertNotContains(page, 'Как тебя звать')
        guest = Client()
        self.assertContains(guest.get(reverse('room', args=[room.code])), 'Как тебя звать')


class FriendshipTests(TestCase):
    def setUp(self):
        cache.clear()
        self.anya = User.objects.create_user('anya', password='karakuli-2026')
        self.petya = User.objects.create_user('petya', password='karakuli-2026')
        for person in (self.anya, self.petya):
            EmailCheck.objects.create(user=person, confirmed=True)
        self.client.force_login(self.anya)

    def other(self):
        guest = Client()
        guest.force_login(self.petya)
        return guest

    def ask(self, username='petya', client=None):
        return (client or self.client).post('/friends/add/', {'username': username})

    def test_request_then_accept(self):
        self.ask()
        row = Friendship.objects.get()
        self.assertFalse(row.accepted)
        self.assertEqual([item['person'] for item in Friendship.friends_of(self.anya)], [])
        petya = self.other()
        self.assertContains(petya.get('/friends/'), 'anya')
        petya.post(f'/friends/{row.pk}/answer/', {'action': 'accept'})
        self.assertEqual([item['person'] for item in Friendship.friends_of(self.anya)], [self.petya])
        self.assertEqual([item['person'] for item in Friendship.friends_of(self.petya)], [self.anya])

    def test_decline_removes_the_request(self):
        self.ask()
        row = Friendship.objects.get()
        self.other().post(f'/friends/{row.pk}/answer/', {'action': 'decline'})
        self.assertEqual(Friendship.objects.count(), 0)

    def test_only_the_addressee_answers(self):
        self.ask()
        row = Friendship.objects.get()
        self.assertEqual(self.client.post(f'/friends/{row.pk}/answer/', {'action': 'accept'}).status_code, 404)
        row.refresh_from_db()
        self.assertFalse(row.accepted)

    def test_counter_request_becomes_friendship(self):
        self.ask()
        self.ask('anya', self.other())
        self.assertEqual(Friendship.objects.count(), 1)
        self.assertTrue(Friendship.objects.get().accepted)

    def test_no_duplicates_and_no_self(self):
        self.ask()
        self.ask()
        self.ask('anya')
        self.assertEqual(Friendship.objects.count(), 1)

    def test_friendship_can_be_dropped(self):
        self.ask()
        Friendship.objects.update(accepted=True)
        row = Friendship.objects.get()
        self.assertEqual(self.client.post(f'/friends/{row.pk}/remove/').status_code, 302)
        self.assertEqual(Friendship.objects.count(), 0)

    def test_strangers_cannot_drop_other_friendships(self):
        self.ask()
        outsider = Client()
        kot = User.objects.create_user('kot', password='karakuli-2026')
        EmailCheck.objects.create(user=kot, confirmed=True)
        outsider.force_login(kot)
        row = Friendship.objects.get()
        self.assertEqual(outsider.post(f'/friends/{row.pk}/remove/').status_code, 404)
        self.assertEqual(Friendship.objects.count(), 1)

    def test_search_hides_self_and_known_people(self):
        self.ask()
        EmailCheck.objects.create(user=User.objects.create_user('anyuta', password='karakuli-2026'), confirmed=True)
        page = self.client.get('/friends/', {'q': 'an'})
        self.assertContains(page, 'anyuta')
        found = [person.username for person in page.context['found']]
        self.assertEqual(found, ['anyuta'])

    def test_friends_page_needs_login(self):
        guest = Client()
        for url in ['/friends/', '/friends/add/']:
            with self.subTest(url=url):
                self.assertEqual(guest.get(url).status_code, 302)


class EmailConfirmationTests(TestCase):
    def setUp(self):
        cache.clear()
        mail.outbox = []
        self.password = 'karakuli-2026'

    def register(self, username='anya', client=None):
        return (client or self.client).post('/accounts/register/', {
            'username': username, 'email': f'{username}@example.ru',
            'password1': self.password, 'password2': self.password,
        })

    def link(self):
        body = mail.outbox[-1].body
        return [word for word in body.split() if '/accounts/confirm/' in word][0]

    def test_letter_goes_out_on_registration(self):
        self.register()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['anya@example.ru'])
        self.assertIn('/accounts/confirm/', mail.outbox[0].body)
        self.assertFalse(EmailCheck.objects.get().confirmed)

    def test_link_confirms_once(self):
        self.register()
        address = self.link()
        self.assertEqual(self.client.get(address).status_code, 200)
        self.assertTrue(EmailCheck.objects.get().confirmed)
        # Второй переход по той же ссылке уже не работает: токен стёрт.
        self.assertEqual(self.client.get(address).status_code, 404)

    def test_wrong_and_stale_links_refused(self):
        self.register()
        address = self.link()
        self.assertEqual(self.client.get('/accounts/confirm/not-a-real-token/').status_code, 404)
        EmailCheck.objects.update(sent_at=timezone.now() - timedelta(days=2))
        self.assertEqual(self.client.get(address).status_code, 404)
        self.assertFalse(EmailCheck.objects.get().confirmed)

    def test_friends_wait_for_confirmation(self):
        self.register('anya')
        other = User.objects.create_user('petya', password=self.password)
        EmailCheck.objects.create(user=other, confirmed=True)
        page = self.client.get('/friends/', {'q': 'petya'})
        self.assertFalse(page.context['confirmed'])
        self.assertEqual(list(page.context['found']), [])
        self.client.post('/friends/add/', {'username': 'petya'})
        self.assertEqual(Friendship.objects.count(), 0)
        self.client.get(self.link())
        self.client.post('/friends/add/', {'username': 'petya'})
        self.assertEqual(Friendship.objects.count(), 1)

    def test_unconfirmed_people_are_not_found(self):
        self.register('anya')
        self.client.get(self.link())
        User.objects.create_user('petya', password=self.password)
        EmailCheck.objects.create(user=User.objects.get(username='petya'), confirmed=False)
        self.assertEqual(list(self.client.get('/friends/', {'q': 'petya'}).context['found']), [])

    def test_resend_is_paced(self):
        self.register()
        self.client.post('/accounts/confirm/resend/')
        self.assertEqual(len(mail.outbox), 1)
        EmailCheck.objects.update(sent_at=timezone.now() - timedelta(minutes=2))
        self.client.post('/accounts/confirm/resend/')
        self.assertEqual(len(mail.outbox), 2)
        # Новое письмо обесценивает старую ссылку.
        self.assertEqual(self.client.get(self.link()).status_code, 200)

    def test_one_account_per_address(self):
        self.register('anya')
        stranger = Client()
        answer = stranger.post('/accounts/register/', {
            'username': 'anya-two', 'email': 'ANYA@example.ru',
            'password1': self.password, 'password2': self.password,
        })
        self.assertEqual(answer.status_code, 200)
        self.assertContains(answer, 'уже заведён аккаунт')
        self.assertEqual(User.objects.count(), 1)

    def test_drawing_needs_no_confirmation(self):
        self.register()
        room = Room.objects.create()
        self.client.get(reverse('room', args=[room.code]))
        answer = self.client.post(reverse('strokes', args=[room.code]), {
            'client_id': str(uuid4()), 'data': {'color': '#5350b9', 'width': 6, 'points': [[0.1, 0.1]]},
        }, content_type='application/json')
        self.assertEqual(answer.status_code, 201)


class InviteTests(TestCase):
    def setUp(self):
        cache.clear()
        self.anya = User.objects.create_user('anya', password='karakuli-2026')
        self.petya = User.objects.create_user('petya', password='karakuli-2026')
        self.kot = User.objects.create_user('kot', password='karakuli-2026')
        for person in (self.anya, self.petya, self.kot):
            EmailCheck.objects.create(user=person, confirmed=True)
        Friendship.objects.create(from_user=self.anya, to_user=self.petya, accepted=True)
        self.room = Room.objects.create(title='Ночные каракули')
        self.url = reverse('invite', args=[self.room.code])
        self.client.force_login(self.anya)
        self.client.get(reverse('room', args=[self.room.code]))

    def call(self, username='petya', client=None):
        return (client or self.client).post(self.url, {'username': username}, content_type='application/json')

    def test_friend_gets_the_invite(self):
        answer = self.call()
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json()['invited'], 'petya')
        row = Invite.objects.get()
        self.assertEqual((row.from_user, row.to_user, row.room), (self.anya, self.petya, self.room))
        guest = Client()
        guest.force_login(self.petya)
        page = guest.get('/friends/')
        self.assertContains(page, 'Ночные каракули')
        self.assertContains(page, str(self.room.code))

    def test_only_friends_can_be_called(self):
        self.assertEqual(self.call('kot').status_code, 400)
        self.assertEqual(self.call('нет-такого').status_code, 400)
        self.assertEqual(Invite.objects.count(), 0)

    def test_pending_request_is_not_friendship(self):
        Friendship.objects.update(accepted=False)
        self.assertEqual(self.call().status_code, 400)
        self.assertEqual(Invite.objects.count(), 0)

    def test_second_call_does_not_pile_up(self):
        self.call()
        first = Invite.objects.get().created_at
        self.call()
        self.assertEqual(Invite.objects.count(), 1)
        self.assertGreaterEqual(Invite.objects.get().created_at, first)

    def test_guests_and_unconfirmed_cannot_call(self):
        stranger = Client()
        stranger.get(reverse('room', args=[self.room.code]))
        self.assertEqual(self.call(client=stranger).status_code, 403)
        EmailCheck.objects.filter(user=self.anya).update(confirmed=False)
        self.assertEqual(self.call().status_code, 403)
        self.assertEqual(Invite.objects.count(), 0)

    def test_room_must_be_opened_first(self):
        outsider = Client()
        outsider.force_login(self.petya)
        self.assertEqual(outsider.post(self.url, {'username': 'anya'}, content_type='application/json').status_code, 403)

    def test_invite_can_be_hidden(self):
        self.call()
        guest = Client()
        guest.force_login(self.petya)
        row = Invite.objects.get()
        self.assertEqual(guest.post(f'/friends/invites/{row.pk}/hide/').status_code, 302)
        self.assertEqual(Invite.objects.count(), 0)

    def test_strangers_cannot_hide_invites(self):
        self.call()
        row = Invite.objects.get()
        self.assertEqual(self.client.post(f'/friends/invites/{row.pk}/hide/').status_code, 404)
        self.assertEqual(Invite.objects.count(), 1)

    def test_room_page_offers_only_friends(self):
        page = self.client.get(reverse('room', args=[self.room.code]))
        names = [item['person'].username for item in page.context['company']]
        self.assertEqual(names, ['petya'])

    def test_old_invites_are_swept(self):
        self.call()
        Invite.objects.update(created_at=timezone.now() - timedelta(days=10))
        call_command('purge_rooms', '--days', '30', stdout=StringIO())
        self.assertEqual(Invite.objects.count(), 0)


class LayerTests(TestCase):
    def setUp(self):
        cache.clear()
        self.room = Room.objects.create()
        self.url = reverse('strokes', args=[self.room.code])
        self.add_url = reverse('add_layer', args=[self.room.code])
        self.join()

    def join(self, client=None):
        (client or self.client).get(reverse('room', args=[self.room.code]))

    def draw(self, layer=None, client=None):
        payload = {'client_id': str(uuid4()), 'data': {'color': '#5350b9', 'width': 6, 'points': [[0.2, 0.3]]}}
        if layer is not None:
            payload['layer'] = layer
        return (client or self.client).post(self.url, payload, content_type='application/json')

    def add(self, title=None, client=None):
        body = {'title': title} if title is not None else {}
        return (client or self.client).post(self.add_url, body, content_type='application/json')

    def edit(self, pk, body, client=None):
        return (client or self.client).post(reverse('edit_layer', args=[self.room.code, pk]), body, content_type='application/json')

    def layers(self, client=None):
        return (client or self.client).get(self.url, {'rev': 0}).json()['layers']

    def test_first_stroke_gets_a_personal_layer(self):
        self.draw()
        layer = Layer.objects.get()
        self.assertEqual(layer.title, 'Мой слой')
        self.assertEqual(Stroke.objects.get().layer, layer)
        self.assertEqual([row['mine'] for row in self.layers()], [True])

    def test_new_layer_goes_on_top_and_takes_strokes(self):
        self.draw()
        top = self.add('Тени').json()['id']
        self.assertEqual(Layer.objects.get(pk=top).position, 1)
        self.draw(layer=top)
        self.assertEqual(Stroke.objects.filter(layer_id=top).count(), 1)

    def test_layers_are_personal(self):
        mine = self.add('Моё').json()['id']
        neighbour = Client()
        self.join(neighbour)
        theirs = self.add('Чужое', client=neighbour).json()['id']
        self.assertEqual(self.edit(theirs, {'title': 'Переименую чужое'}).status_code, 404)
        self.assertEqual(neighbour.post(reverse('drop_layer', args=[self.room.code, mine])).status_code, 404)
        # Чужой слой видно, но он не помечен своим.
        rows = {row['id']: row['mine'] for row in self.layers()}
        self.assertEqual(rows[mine], True)
        self.assertEqual(rows[theirs], False)

    def test_stroke_cannot_land_on_a_foreign_layer(self):
        neighbour = Client()
        self.join(neighbour)
        theirs = self.add('Чужое', client=neighbour).json()['id']
        self.draw(layer=theirs)
        # Штрих ушёл в собственный слой автора, а не в чужой.
        stroke = Stroke.objects.get()
        self.assertNotEqual(stroke.layer_id, theirs)
        self.assertEqual(Layer.objects.get(pk=stroke.layer_id).title, 'Мой слой')

    def test_rename_hide_and_reorder(self):
        first = self.add('Низ').json()['id']
        second = self.add('Верх').json()['id']
        self.assertEqual(self.edit(second, {'title': '  Небо  '}).status_code, 200)
        self.assertEqual(Layer.objects.get(pk=second).title, 'Небо')
        self.assertEqual(self.edit(second, {'title': '   '}).status_code, 400)
        self.edit(second, {'hidden': True})
        self.assertTrue(Layer.objects.get(pk=second).hidden)
        self.edit(second, {'move': 'down'})
        order = [row.pk for row in self.room.layer_set.all()]
        self.assertLess(order.index(second), order.index(first))

    def test_reorder_ignores_other_peoples_layers(self):
        neighbour = Client()
        self.join(neighbour)
        self.add('Чужой нижний', client=neighbour)
        only = self.add('Единственный свой').json()['id']
        before = Layer.objects.get(pk=only).position
        self.edit(only, {'move': 'down'})
        self.assertEqual(Layer.objects.get(pk=only).position, before)

    def test_layer_limit(self):
        for _ in range(Layer.LIMIT):
            self.add()
        self.assertEqual(self.add().status_code, 409)
        self.assertEqual(Layer.objects.count(), Layer.LIMIT)

    def test_deleting_a_layer_hides_its_strokes_for_everyone(self):
        layer = self.add('Черновик').json()['id']
        self.draw(layer=layer)
        stroke = Stroke.objects.get().pk
        watcher = Client()
        self.join(watcher)
        seen = watcher.get(self.url).json()
        answer = self.client.post(reverse('drop_layer', args=[self.room.code, layer]))
        self.assertEqual(answer.json()['hidden'], [stroke])
        self.assertFalse(Layer.objects.filter(pk=layer).exists())
        update = watcher.get(self.url, {'after': stroke, 'rev': seen['rev']}).json()
        self.assertEqual([(c['id'], c['hidden']) for c in update['changes']], [(stroke, True)])

    def test_layer_list_travels_only_when_something_changed(self):
        # Пока слоёв нет, посылать нечего.
        self.assertIsNone(self.client.get(self.url, {'rev': 0}).json()['layers'])
        self.add('Первый')
        answer = self.client.get(self.url, {'rev': 0}).json()
        self.assertIsNotNone(answer['layers'])
        current = self.client.get(self.url, {'rev': answer['rev']}).json()
        self.assertIsNone(current['layers'])
        self.add('Ещё один')
        self.assertIsNotNone(self.client.get(self.url, {'rev': current['rev']}).json()['layers'])

    def test_guests_cannot_touch_layers(self):
        layer = self.add().json()['id']
        stranger = Client()
        self.assertEqual(stranger.post(self.add_url, {}, content_type='application/json').status_code, 403)
        self.assertEqual(stranger.post(reverse('edit_layer', args=[self.room.code, layer]), {}, content_type='application/json').status_code, 403)
        self.assertEqual(stranger.post(reverse('drop_layer', args=[self.room.code, layer])).status_code, 403)

    def test_eraser_is_a_flag_not_a_white_colour(self):
        payload = {'client_id': str(uuid4()), 'data': {'color': '#ffffff', 'width': 9, 'erase': True, 'points': [[0.4, 0.4]]}}
        self.assertEqual(self.client.post(self.url, payload, content_type='application/json').status_code, 201)
        self.assertIs(Stroke.objects.get().data['erase'], True)
        row = self.client.get(self.url).json()['strokes'][0]
        self.assertIs(row['data']['erase'], True)

    def paint(self, data):
        payload = {'client_id': str(uuid4()), 'data': data}
        return self.client.post(self.url, payload, content_type='application/json')

    def test_translucent_strokes_are_accepted(self):
        data = {'color': '#5350b9', 'width': 6, 'alpha': 0.4, 'points': [[0.1, 0.1], [0.3, 0.3]]}
        self.assertEqual(self.paint(data).status_code, 201)
        self.assertEqual(Stroke.objects.get().data['alpha'], 0.4)

    def test_impossible_transparency_is_refused(self):
        for value in (0, 2, -1, 'half', None):
            data = {'color': '#5350b9', 'width': 6, 'alpha': value, 'points': [[0.1, 0.1]]}
            self.assertEqual(self.paint(data).status_code, 400, value)

    def test_eraser_flag_must_be_a_boolean(self):
        for value in ['yes', 1, None, {}]:
            with self.subTest(value=value):
                payload = {'client_id': str(uuid4()), 'data': {'color': '#ffffff', 'width': 9, 'erase': value, 'points': [[0.4, 0.4]]}}
                self.assertEqual(self.client.post(self.url, payload, content_type='application/json').status_code, 400)
        self.assertEqual(Stroke.objects.count(), 0)

    def test_strokes_carry_their_layer(self):
        layer = self.add('Контур').json()['id']
        self.draw(layer=layer)
        row = self.client.get(self.url).json()['strokes'][0]
        self.assertEqual(row['layer'], layer)


class GameTests(TestCase):
    """Испорченный телефон: раздача альбомов, смена фаз и защита чужих ходов."""

    def setUp(self):
        cache.clear()
        self.room = Room.objects.create(title='Игра')
        self.people = {}
        for name in ['Аня', 'Петя', 'Кот']:
            client = Client()
            client.get(reverse('room', args=[self.room.code]))
            self.people[name] = client
        self.host = self.people['Аня']

    def url(self, suffix=''):
        names = {'': 'game', 'join': 'game_join', 'start': 'game_start', 'hand-in': 'game_hand_in', 'albums': 'game_albums'}
        return reverse(names[suffix], args=[self.room.code])

    def join(self, name):
        return self.people[name].post(self.url('join'), {'name': name}, content_type='application/json')

    def everyone_joins(self):
        for name in self.people:
            self.join(name)

    def look(self, name):
        return self.people[name].get(self.url()).json()

    def say(self, name, text):
        return self.people[name].post(self.url('hand-in'), {'text': text}, content_type='application/json')

    def draw(self, name):
        picture = [{'color': '#5350b9', 'width': 6, 'points': [[0.2, 0.2], [0.7, 0.6]]}]
        return self.people[name].post(self.url('hand-in'), {'picture': picture}, content_type='application/json')

    def play_step(self, step):
        for name in self.people:
            if step % 2 == 0:
                self.say(name, 'шаг ' + str(step))
            else:
                self.draw(name)

    def test_empty_room_answers_like_a_lobby(self):
        # Страница разбирает ответ одинаково, поэтому пустой стол не отвечает огрызком.
        empty = self.look('Аня')
        self.join('Аня')
        self.assertEqual(empty['state'], 'none')
        self.assertEqual(set(empty), set(self.look('Аня')))

    def test_lobby_gathers_players(self):
        self.assertEqual(self.look('Аня')['state'], 'none')
        self.join('Аня')
        self.assertTrue(self.look('Аня')['host'])
        self.everyone_joins()
        state = self.look('Петя')
        self.assertEqual([p['name'] for p in state['players']], ['Аня', 'Петя', 'Кот'])
        self.assertFalse(state['host'])

    def test_name_is_required_and_trimmed(self):
        empty = self.people['Аня'].post(self.url('join'), {'name': '   '}, content_type='application/json')
        self.assertEqual(empty.status_code, 400)
        self.people['Аня'].post(self.url('join'), {'name': '  Аня   Б  '}, content_type='application/json')
        self.assertEqual(Player.objects.get().name, 'Аня Б')

    def test_only_host_starts_and_needs_company(self):
        self.join('Аня')
        self.assertEqual(self.host.post(self.url('start')).status_code, 409)
        self.join('Петя')
        self.assertEqual(self.people['Петя'].post(self.url('start')).status_code, 403)
        self.assertEqual(self.host.post(self.url('start')).status_code, 200)
        self.assertEqual(Game.objects.get().state, Game.PHRASE)

    def test_first_step_asks_everyone_for_a_phrase(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        for name in self.people:
            task = self.look(name)['task']
            self.assertEqual(task['kind'], Game.PHRASE)
            self.assertIsNone(task['source'])
        albums = {self.look(name)['task']['album'] for name in self.people}
        self.assertEqual(albums, {0, 1, 2})

    def test_album_moves_to_the_next_player(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        self.say('Аня', 'кот в сапогах')
        self.say('Петя', 'дом на холме')
        self.say('Кот', 'рыба мечты')
        game = Game.objects.get()
        self.assertEqual(game.state, Game.DRAWING)
        self.assertEqual(game.step, 1)
        task = self.look('Аня')['task']
        self.assertEqual(task['kind'], Game.DRAWING)
        self.assertNotEqual(task['album'], 0)
        self.assertEqual(task['source']['text'], 'рыба мечты')

    def test_phrase_step_follows_a_drawing(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        self.play_step(0)
        self.play_step(1)
        game = Game.objects.get()
        self.assertEqual((game.state, game.step), (Game.PHRASE, 2))
        source = self.look('Аня')['task']['source']
        self.assertEqual(source['kind'], Game.DRAWING)
        self.assertIsNotNone(source['picture'])

    def test_game_ends_after_a_full_circle(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        for step in range(3):
            self.play_step(step)
        self.assertEqual(Game.objects.get().state, Game.DONE)
        self.assertIsNone(self.look('Аня')['task'])

    def test_deadline_closes_the_step_with_empty_cells(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        self.say('Аня', 'успела')
        Game.objects.update(deadline=timezone.now() - timedelta(seconds=1))
        state = self.look('Петя')
        self.assertEqual(state['step'], 1)
        self.assertEqual(Entry.objects.filter(step=0, missed=True).count(), 2)
        sources = [self.look(name)['task']['source'] for name in self.people]
        self.assertEqual(sum(1 for item in sources if item['missed']), 2)

    def test_answer_can_be_corrected_until_the_step_closes(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        self.say('Аня', 'первый вариант')
        self.say('Аня', 'второй вариант')
        self.assertEqual(Entry.objects.filter(step=0).count(), 1)
        self.assertEqual(Entry.objects.get(step=0).text, 'второй вариант')

    def test_wrong_kind_of_answer_is_refused(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        self.assertEqual(self.draw('Аня').status_code, 400)
        self.assertEqual(self.say('Аня', '   ').status_code, 400)
        self.play_step(0)
        self.assertEqual(self.say('Аня', 'а теперь словами').status_code, 400)

    def test_broken_picture_is_refused(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        self.play_step(0)
        for picture in ['рисунок', [{'color': 'red', 'width': 6, 'points': [[0, 0]]}], [{'color': '#123456'}]]:
            with self.subTest(picture=picture):
                answer = self.people['Аня'].post(self.url('hand-in'), {'picture': picture}, content_type='application/json')
                self.assertEqual(answer.status_code, 400)

    def test_outsiders_cannot_play(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        stranger = Client()
        stranger.get(reverse('room', args=[self.room.code]))
        sneak = stranger.post(self.url('hand-in'), {'text': 'я мимо проходил'}, content_type='application/json')
        self.assertEqual(sneak.status_code, 409)
        guest = Client()
        self.assertEqual(guest.get(self.url()).status_code, 403)
        self.assertEqual(guest.post(self.url('join'), {'name': 'Гость'}, content_type='application/json').status_code, 403)

    def test_latecomers_wait_for_the_next_game(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        late = Client()
        late.get(reverse('room', args=[self.room.code]))
        answer = late.post(self.url('join'), {'name': 'Опоздун'}, content_type='application/json')
        self.assertEqual(answer.status_code, 409)

    def test_chains_hide_until_the_end(self):
        self.everyone_joins()
        self.host.post(self.url('start'))
        self.assertEqual(self.host.get(self.url('albums')).status_code, 409)
        for step in range(3):
            self.play_step(step)
        chains = self.host.get(self.url('albums')).json()['albums']
        self.assertEqual(len(chains), 3)
        self.assertEqual({chain['started_by'] for chain in chains}, {'Аня', 'Петя', 'Кот'})
        for chain in chains:
            kinds = [cell['kind'] for cell in chain['cells']]
            self.assertEqual(kinds, [Game.PHRASE, Game.DRAWING, Game.PHRASE])
            self.assertEqual(len({cell['author'] for cell in chain['cells']}), 3)


class GameScreenTests(TestCase):
    """Страница игры: вход по той же ссылке, что и на холст, и путь к ней с главной."""

    def setUp(self):
        cache.clear()
        self.room = Room.objects.create(title='Игра')

    def test_page_opens_for_guests(self):
        response = self.client.get(reverse('play', args=[self.room.code]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('game_join', args=[self.room.code]))
        self.assertContains(response, reverse('game_albums', args=[self.room.code]))

    def test_lobby_explains_the_game(self):
        # Правила показываются сценками: без разметки и скрипта их неоткуда взять.
        page = self.client.get(reverse('play', args=[self.room.code]))
        self.assertContains(page, 'howto-slide')
        self.assertContains(page, 'js/howto.js')

    def test_unknown_room_is_not_found(self):
        self.assertEqual(self.client.get(reverse('play', args=[uuid4()])).status_code, 404)

    def test_game_link_alone_gives_access(self):
        # Ссылка на игру — такой же ключ, как ссылка на комнату: холст открывать необязательно.
        self.client.get(reverse('play', args=[self.room.code]))
        answer = self.client.post(
            reverse('game_join', args=[self.room.code]), {'name': 'Аня'}, content_type='application/json',
        )
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(Player.objects.get().name, 'Аня')

    def test_game_leads_back_to_the_canvas(self):
        page = self.client.get(reverse('play', args=[self.room.code]))
        self.assertContains(page, reverse('room', args=[self.room.code]))

    def test_home_gathers_a_game_in_a_fresh_room(self):
        response = self.client.post(reverse('create_room'), {'title': 'Испорченный телефон', 'next': 'play'})
        fresh = Room.objects.exclude(pk=self.room.pk).get()
        self.assertRedirects(response, reverse('play', args=[fresh.code]))

    def test_room_without_the_game_still_opens_the_canvas(self):
        response = self.client.post(reverse('create_room'), {'title': 'Наша мастерская'})
        fresh = Room.objects.exclude(pk=self.room.pk).get()
        self.assertRedirects(response, reverse('room', args=[fresh.code]))

    def test_history_leads_back_to_the_finished_chains(self):
        user = User.objects.create_user('anya', password='karakuli-2026')
        self.client.force_login(user)
        self.client.get(reverse('play', args=[self.room.code]))
        Game.objects.create(room=self.room, host=uuid4(), state=Game.DONE)
        page = self.client.get(reverse('rooms_history'))
        self.assertContains(page, reverse('play', args=[self.room.code]))
        self.assertContains(page, 'Цепочки')

    def test_game_page_is_remembered_in_the_history(self):
        user = User.objects.create_user('anya', password='karakuli-2026')
        self.client.force_login(user)
        self.client.get(reverse('play', args=[self.room.code]))
        self.assertEqual(Visit.objects.filter(user=user, room=self.room).count(), 1)


class MailOverHttpTests(TestCase):
    """Отправка через API Unisender: у бокса закрыты почтовые порты."""

    def setUp(self):
        self.backend = UnisenderBackend()

    def letter(self):
        return EmailMessage('Привет', 'Текст письма', 'Draw Verse <drawverse@yandex.ru>', ['anya@example.ru'])

    def answer(self, body):
        """Подсовываем ответ API вместо настоящего запроса."""
        fake = MagicMock()
        fake.read.return_value = json.dumps(body).encode()
        fake.__enter__.return_value = fake
        return fake

    @override_settings(UNISENDER_KEY='ключ')
    def test_letter_turns_into_an_api_call(self):
        with patch('urllib.request.urlopen', return_value=self.answer({'status': 'success'})) as call:
            self.assertEqual(self.backend.send_messages([self.letter()]), 1)
        ask = call.call_args[0][0]
        self.assertEqual(ask.headers['X-api-key'], 'ключ')
        payload = json.loads(ask.data.decode())['message']
        self.assertEqual(payload['recipients'], [{'email': 'anya@example.ru'}])
        self.assertEqual(payload['from_email'], 'drawverse@yandex.ru')
        self.assertEqual(payload['from_name'], 'Draw Verse')
        self.assertEqual(payload['subject'], 'Привет')

    @override_settings(UNISENDER_KEY='ключ')
    def test_refusal_is_not_swallowed(self):
        with patch('urllib.request.urlopen', return_value=self.answer({'status': 'error', 'message': 'нет денег'})):
            with self.assertRaises(RuntimeError):
                self.backend.send_messages([self.letter()])

    def refuse(self, code, body):
        """Отказ API вместо настоящего запроса — с телом, как у живого сервиса."""
        refusal = urllib.error.HTTPError('u', code, 'x', {}, io.BytesIO(json.dumps(body).encode()))
        with patch('urllib.request.urlopen', side_effect=refusal):
            with self.assertRaises(RuntimeError) as caught:
                self.backend.send_messages([self.letter()])
        return str(caught.exception)

    @override_settings(UNISENDER_KEY='ключ')
    def test_unknown_key_points_at_the_zone(self):
        # Ключ чужой зоны сервер не отличает от выдуманного: отвечает тем же
        # кодом 114. Сам по себе он ни о чём не говорит, поэтому к отказу
        # едет подсказка — сначала про зону, она виновата чаще.
        said = self.refuse(401, {'status': 'error', 'code': 114, 'message': "User with id '1' not found"})
        self.assertIn('go2.unisender.ru', said)
        self.assertIn('Unisender Go', said)

    @override_settings(UNISENDER_KEY='ключ')
    def test_free_tier_refusal_explains_itself(self):
        said = self.refuse(403, {'status': 'error', 'code': 903, 'message': "On the 'free_tier' tariff it is allowed to send letters only to the 'checked' domains"})
        self.assertIn('тариф', said.lower())

    @override_settings(UNISENDER_KEY='')
    def test_missing_key_is_reported(self):
        with self.assertRaises(RuntimeError):
            self.backend.send_messages([self.letter()])

    @override_settings(UNISENDER_KEY='ключ')
    def test_registration_letter_goes_through_the_api(self):
        with patch('urllib.request.urlopen', return_value=self.answer({'status': 'success'})) as call:
            with override_settings(EMAIL_BACKEND='drawing.mail.UnisenderBackend'):
                self.client.post('/accounts/register/', {
                    'username': 'petya', 'email': 'petya@example.ru',
                    'password1': 'karakuli-2026', 'password2': 'karakuli-2026',
                })
        payload = json.loads(call.call_args[0][0].data.decode())['message']
        self.assertEqual(payload['recipients'], [{'email': 'petya@example.ru'}])
        self.assertIn('accounts/confirm/', payload['body']['plaintext'])


class AvatarTests(TestCase):
    """Картинка профиля: приём, отдача и кружки в комнате."""

    PICTURE = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='

    def setUp(self):
        cache.clear()
        self.anya = User.objects.create_user('anya', password='karakuli-2026')
        EmailCheck.objects.create(user=self.anya, confirmed=True)
        self.client.force_login(self.anya)

    def put(self, picture):
        return self.client.post(reverse('set_avatar'), {'picture': picture}, content_type='application/json')

    def test_picture_is_kept_and_served_as_an_image(self):
        self.assertEqual(self.put(self.PICTURE).status_code, 200)
        answer = self.client.get(reverse('avatar', args=['anya']))
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer['Content-Type'], 'image/png')
        self.assertTrue(answer.content.startswith(bytes.fromhex('89504e47')))

    def test_only_small_png_is_accepted(self):
        for value in ('data:image/jpeg;base64,abc', 'сюда', 'data:image/png;base64,' + 'A' * Avatar.LIMIT):
            self.assertEqual(self.put(value).status_code, 400, value[:20])

    def test_empty_picture_removes_it(self):
        self.put(self.PICTURE)
        self.assertEqual(self.put('').status_code, 200)
        self.assertFalse(Avatar.objects.exists())
        self.assertEqual(self.client.get(reverse('avatar', args=['anya'])).status_code, 404)

    def test_guests_cannot_set_a_picture(self):
        guest = Client()
        self.assertEqual(guest.post(reverse('set_avatar'), {'picture': self.PICTURE},
                                    content_type='application/json').status_code, 302)

    def test_room_shows_who_is_drawing(self):
        self.put(self.PICTURE)
        room = Room.objects.create()
        self.client.get(reverse('room', args=[room.code]))
        self.client.post(reverse('name', args=[room.code]), {'name': 'Аня'}, content_type='application/json')
        people = self.client.get(reverse('strokes', args=[room.code]), {'rev': 0}).json()['people']
        self.assertEqual([person['name'] for person in people], ['Аня'])
        self.assertTrue(people[0]['mine'])
        self.assertIn(reverse('avatar', args=['anya']), people[0]['avatar'])

    def test_guest_in_the_room_gets_a_letter_not_a_picture(self):
        room = Room.objects.create()
        guest = Client()
        guest.get(reverse('room', args=[room.code]))
        people = guest.get(reverse('strokes', args=[room.code]), {'rev': 0}).json()['people']
        self.assertEqual(len(people), 1)
        self.assertIsNone(people[0]['avatar'])


class WorkTests(TestCase):
    """Галерея работ в аккаунте."""

    PREVIEW = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=='

    def setUp(self):
        cache.clear()
        self.anya = User.objects.create_user('anya', password='karakuli-2026')
        EmailCheck.objects.create(user=self.anya, confirmed=True)
        self.client.force_login(self.anya)

    def picture(self):
        return [{'color': '#5350b9', 'width': 6, 'points': [[0.2, 0.3], [0.6, 0.7]]}]

    def create(self, title='Кот'):
        return self.client.post(reverse('works'), {'title': title}, content_type='application/json')

    def save(self, pk, body):
        return self.client.post(reverse('work', args=[pk]), body, content_type='application/json')

    def test_create_save_and_reopen(self):
        pk = self.create().json()['id']
        answer = self.save(pk, {'picture': self.picture(), 'preview': self.PREVIEW})
        self.assertEqual(answer.status_code, 200)
        opened = self.client.get(reverse('work', args=[pk])).json()
        self.assertEqual(opened['title'], 'Кот')
        self.assertEqual(opened['picture'], self.picture())

    def test_gallery_list_has_no_strokes(self):
        pk = self.create().json()['id']
        self.save(pk, {'picture': self.picture(), 'preview': self.PREVIEW})
        cards = self.client.get(reverse('works')).json()['works']
        self.assertEqual(len(cards), 1)
        self.assertNotIn('picture', cards[0])
        self.assertEqual(cards[0]['preview'], self.PREVIEW)

    def test_newest_work_comes_first(self):
        old = self.create('Старая').json()['id']
        fresh = self.create('Свежая').json()['id']
        Work.objects.filter(pk=old).update(updated_at=timezone.now() - timedelta(days=1))
        titles = [card['title'] for card in self.client.get(reverse('works')).json()['works']]
        self.assertEqual(titles, ['Свежая', 'Старая'])
        self.assertNotEqual(old, fresh)

    def test_rename_and_refuse_empty_title(self):
        pk = self.create().json()['id']
        self.assertEqual(self.save(pk, {'title': '  Ночной кот '}).json()['title'], 'Ночной кот')
        self.assertEqual(self.save(pk, {'title': '   '}).status_code, 400)

    def test_broken_picture_and_preview_refused(self):
        pk = self.create().json()['id']
        for picture in ['рисунок', [{'color': 'red', 'width': 6, 'points': [[0, 0]]}], [{'color': '#123456'}]]:
            with self.subTest(picture=picture):
                self.assertEqual(self.save(pk, {'picture': picture}).status_code, 400)
        for preview in ['<script>', 'data:text/html;base64,AAA', 'data:image/png;base64,!!!']:
            with self.subTest(preview=preview):
                self.assertEqual(self.save(pk, {'preview': preview}).status_code, 400)
        self.assertEqual(Work.objects.get(pk=pk).picture, [])

    def test_works_are_private(self):
        pk = self.create().json()['id']
        stranger = Client()
        other = User.objects.create_user('kot', password='karakuli-2026')
        EmailCheck.objects.create(user=other, confirmed=True)
        stranger.force_login(other)
        self.assertEqual(stranger.get(reverse('work', args=[pk])).status_code, 404)
        self.assertEqual(stranger.post(reverse('work', args=[pk]), {'title': 'моё'}, content_type='application/json').status_code, 404)
        self.assertEqual(stranger.post(reverse('drop_work', args=[pk])).status_code, 404)
        self.assertEqual(stranger.get(reverse('works')).json()['works'], [])

    def test_guests_are_sent_to_the_door(self):
        pk = self.create().json()['id']
        guest = Client()
        self.assertEqual(guest.get(reverse('works')).status_code, 302)
        self.assertEqual(guest.post(reverse('drop_work', args=[pk])).status_code, 302)

    def test_delete(self):
        pk = self.create().json()['id']
        self.assertEqual(self.client.post(reverse('drop_work', args=[pk])).status_code, 200)
        self.assertEqual(Work.objects.count(), 0)

    def test_limit(self):
        Work.objects.bulk_create([Work(owner=self.anya, title=f'{i}') for i in range(Work.LIMIT)])
        self.assertEqual(self.create().status_code, 409)

    def test_size_is_chosen_at_birth(self):
        answer = self.client.post(reverse('works'), {'title': 'Портрет', 'width': 800, 'height': 1200}, content_type='application/json')
        self.assertEqual(answer.status_code, 201)
        self.assertEqual((answer.json()['width'], answer.json()['height']), (800, 1200))
        work = Work.objects.get()
        self.assertEqual((work.width, work.height), (800, 1200))

    def test_default_size_when_not_asked(self):
        self.create()
        work = Work.objects.get()
        self.assertEqual((work.width, work.height), (1200, 800))

    def test_impossible_sizes_refused(self):
        for width, height in [(10, 10), (5000, 800), (1200, 0), ('широкий', 800), (None, 800)]:
            with self.subTest(size=(width, height)):
                answer = self.client.post(reverse('works'), {'width': width, 'height': height}, content_type='application/json')
                self.assertEqual(answer.status_code, 400)
        self.assertEqual(Work.objects.count(), 0)

    def test_gallery_page_opens_for_everyone(self):
        guest = Client()
        self.assertEqual(guest.get(reverse('gallery')).status_code, 200)
        self.assertEqual(self.client.get(reverse('gallery')).status_code, 200)


class ProfileAreaTests(TestCase):
    """Плашка профиля: история комнат и настройки."""

    def setUp(self):
        cache.clear()
        self.password = 'karakuli-2026'
        self.anya = User.objects.create_user('anya', password=self.password)
        EmailCheck.objects.create(user=self.anya, confirmed=True)
        self.room = Room.objects.create(title='Ночные каракули')
        self.client.force_login(self.anya)

    def test_visit_is_remembered(self):
        self.client.get(reverse('room', args=[self.room.code]))
        visit = Visit.objects.get()
        self.assertEqual((visit.user, visit.room), (self.anya, self.room))
        # Повторный заход не плодит записи, а обновляет время.
        first = visit.last_seen
        Visit.objects.update(last_seen=timezone.now() - timedelta(hours=1))
        self.client.get(reverse('room', args=[self.room.code]))
        self.assertEqual(Visit.objects.count(), 1)
        self.assertGreater(Visit.objects.get().last_seen, first - timedelta(hours=1))

    def test_guest_visit_is_not_remembered(self):
        guest = Client()
        guest.get(reverse('room', args=[self.room.code]))
        self.assertEqual(Visit.objects.count(), 0)

    def test_history_shows_only_my_rooms(self):
        self.client.get(reverse('room', args=[self.room.code]))
        stranger_room = Room.objects.create(title='Чужая комната')
        other = User.objects.create_user('kot', password=self.password)
        Visit.objects.create(user=other, room=stranger_room)
        page = self.client.get(reverse('rooms_history'))
        self.assertContains(page, 'Ночные каракули')
        self.assertNotContains(page, 'Чужая комната')

    def test_history_counts_strokes_and_notices_a_game(self):
        self.client.get(reverse('room', args=[self.room.code]))
        Stroke.objects.create(room=self.room, client_id=uuid4(), data={'points': []})
        Stroke.objects.create(room=self.room, client_id=uuid4(), data={'points': []}, hidden=True)
        Game.objects.create(room=self.room, host=uuid4(), state=Game.DONE)
        page = self.client.get(reverse('rooms_history'))
        self.assertContains(page, 'штрихов: 1')
        self.assertContains(page, 'сыграна')

    def test_password_change_keeps_you_signed_in(self):
        answer = self.client.post(reverse('profile'), {
            'old_password': self.password,
            'new_password1': 'novye-karakuli-2026',
            'new_password2': 'novye-karakuli-2026',
        })
        self.assertEqual(answer.status_code, 200)
        self.assertContains(answer, 'Пароль обновлён')
        self.anya.refresh_from_db()
        self.assertTrue(self.anya.check_password('novye-karakuli-2026'))
        self.assertEqual(self.client.get(reverse('profile')).status_code, 200)

    def test_wrong_old_password_is_refused(self):
        answer = self.client.post(reverse('profile'), {
            'old_password': 'не-тот-пароль',
            'new_password1': 'novye-karakuli-2026',
            'new_password2': 'novye-karakuli-2026',
        })
        self.assertEqual(answer.status_code, 200)
        self.anya.refresh_from_db()
        self.assertTrue(self.anya.check_password(self.password))

    def test_pages_need_login(self):
        guest = Client()
        for name in ['rooms_history', 'profile']:
            with self.subTest(name=name):
                self.assertEqual(guest.get(reverse(name)).status_code, 302)

    def test_drawer_replaces_the_canvas_link(self):
        page = self.client.get('/')
        self.assertContains(page, 'Профиль')
        self.assertContains(page, 'Настроить профиль')
        self.assertNotContains(page, 'Открыть холст')
        guest = Client()
        self.assertNotContains(guest.get('/'), 'Открыть холст')


class EnvFileTests(TestCase):
    """Чтение .env: файл с настройками не скрипт, и разбирать его должен не шелл."""

    def read(self, text):
        path = Path(tempfile.mkdtemp()) / '.env'
        path.write_text(text, encoding='utf-8')
        load(path)
        return path

    def test_plain_lines_reach_the_environment(self):
        self.read('DRAW_TEST_PLAIN=привет\n')
        self.assertEqual(os.environ['DRAW_TEST_PLAIN'], 'привет')

    def test_shell_special_characters_survive(self):
        # Такой ключ сгенерировал сам Django, и на нём падало `. ./.env`.
        key = '@tr#6q4m--y_omh*4jxy0m6oxi7s6piiry0f(ts#9wn%tx-@9l'
        self.read(f'DRAW_TEST_KEY={key}\n')
        self.assertEqual(os.environ['DRAW_TEST_KEY'], key)

    def test_comments_and_quotes_are_understood(self):
        self.read('# это пояснение\nDRAW_TEST_QUOTED="тихо  так"\n\n')
        self.assertEqual(os.environ['DRAW_TEST_QUOTED'], 'тихо  так')
        self.assertNotIn('# это пояснение', os.environ)

    def test_environment_wins_over_the_file(self):
        # Systemd и рабочие скрипты главнее: файл только дополняет.
        os.environ['DRAW_TEST_SET'] = 'снаружи'
        self.read('DRAW_TEST_SET=из файла\n')
        self.assertEqual(os.environ['DRAW_TEST_SET'], 'снаружи')

    def test_missing_file_is_not_a_failure(self):
        load(Path(tempfile.mkdtemp()) / 'нет-такого')

    def tearDown(self):
        for name in [n for n in os.environ if n.startswith('DRAW_TEST_')]:
            del os.environ[name]


class PasswordResetTests(TestCase):
    """Восстановление пароля: ссылка из письма, одна попытка, чужому не достаётся."""

    def setUp(self):
        cache.clear()
        self.password = 'karakuli-2026'
        self.new = 'zakoryuchki-2026'
        self.person = User.objects.create_user('anya', 'anya@example.ru', self.password)
        EmailCheck.objects.create(user=self.person, confirmed=False, sent_at=timezone.now())

    def ask(self, address='anya@example.ru', client=None):
        return (client or self.client).post('/accounts/forgot/', {'email': address})

    def link(self):
        return [word for word in mail.outbox[-1].body.split() if '/accounts/reset/' in word][0]

    def test_letter_carries_a_working_link(self):
        self.ask()
        self.assertEqual(mail.outbox[-1].to, ['anya@example.ru'])
        page = self.client.get(self.link())
        self.assertEqual(page.status_code, 200)
        answer = self.client.post(self.link(), {'new_password1': self.new, 'new_password2': self.new})
        self.assertEqual(answer.status_code, 302)
        self.assertTrue(User.objects.get(username='anya').check_password(self.new))

    def test_link_works_only_once(self):
        self.ask()
        address = self.link()
        self.client.post(address, {'new_password1': self.new, 'new_password2': self.new})
        # Токен считается из хеша пароля: сменили пароль — ссылка умерла сама.
        self.assertEqual(self.client.get(address).status_code, 404)

    def test_new_password_lets_you_in(self):
        self.ask()
        self.client.post(self.link(), {'new_password1': self.new, 'new_password2': self.new})
        self.assertEqual(self.client.post('/accounts/login/', {'username': 'anya', 'password': self.new}).status_code, 302)
        self.assertEqual(self.client.get('/friends/').status_code, 200)

    def test_old_password_stops_working(self):
        self.ask()
        self.client.post(self.link(), {'new_password1': self.new, 'new_password2': self.new})
        self.client.post('/accounts/login/', {'username': 'anya', 'password': self.password})
        self.assertEqual(self.client.get('/friends/').status_code, 302)

    def test_weak_passwords_refused(self):
        self.ask()
        answer = self.client.post(self.link(), {'new_password1': '12345678', 'new_password2': '12345678'})
        self.assertEqual(answer.status_code, 200)
        self.assertTrue(User.objects.get(username='anya').check_password(self.password))

    def test_walking_the_link_confirms_the_address(self):
        # Письмо пришло на этот ящик, значит ящик его. Подтверждать отдельно незачем.
        self.ask()
        self.client.post(self.link(), {'new_password1': self.new, 'new_password2': self.new})
        self.assertTrue(EmailCheck.objects.get(user=self.person).confirmed)

    def test_unknown_address_gives_the_same_answer(self):
        known = self.ask()
        cache.clear()
        stranger = self.ask('nobody@example.ru')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(stranger.status_code, known.status_code)
        self.assertContains(stranger, 'Запрос принят')

    def test_made_up_links_refused(self):
        self.assertEqual(self.client.get('/accounts/reset/xx/yy/').status_code, 404)
        self.ask()
        spoiled = self.link().rsplit('/', 2)[0] + '/not-a-real-token/'
        self.assertEqual(self.client.get(spoiled).status_code, 404)

    def test_stale_link_refused(self):
        self.ask()
        address = self.link()
        # Время подкручиваем у самого генератора: срок зашит в токен.
        later = datetime.now() + timedelta(days=2)
        with patch('django.contrib.auth.tokens.PasswordResetTokenGenerator._now', return_value=later):
            self.assertEqual(self.client.get(address).status_code, 404)

    def test_asking_is_paced(self):
        for _ in range(6):
            self.ask()
        # Иначе формой можно засыпать письмами чужой ящик.
        self.assertEqual(len(mail.outbox), 5)

    def test_login_page_offers_the_way_out(self):
        page = self.client.get('/accounts/login/')
        self.assertContains(page, '/accounts/forgot/')
        self.assertContains(self.client.get('/accounts/forgot/'), 'auth-art')


class WorkLayerTests(TestCase):
    """Слои личного холста: у работы они свои, и штрихи держатся за их номера."""

    def setUp(self):
        self.anya = User.objects.create_user('anya', password='karakuli-2026')
        EmailCheck.objects.create(user=self.anya, confirmed=True)
        self.client.force_login(self.anya)
        self.pk = self.client.post(reverse('works'), {'title': 'Кот'}, content_type='application/json').json()['id']

    def stroke(self, layer=None):
        data = {'color': '#5350b9', 'width': 6, 'points': [[0.2, 0.3], [0.6, 0.7]]}
        return data if layer is None else {**data, 'layer': layer}

    def save(self, body):
        return self.client.post(reverse('work', args=[self.pk]), body, content_type='application/json')

    def test_layers_and_strokes_come_back_together(self):
        layers = [{'id': 0, 'title': 'Фон', 'hidden': False}, {'id': 3, 'title': 'Кот', 'hidden': True}]
        picture = [self.stroke(), self.stroke(0), self.stroke(3)]
        self.assertEqual(self.save({'layers': layers, 'picture': picture}).status_code, 200)
        opened = self.client.get(reverse('work', args=[self.pk])).json()
        self.assertEqual(opened['layers'], layers)
        self.assertEqual([item.get('layer') for item in opened['picture']], [None, 0, 3])

    def test_stroke_on_a_layer_that_does_not_exist_refused(self):
        # Иначе штрих остался бы висеть в никуда: рисовать его было бы нечем.
        answer = self.save({'layers': [{'id': 0, 'title': 'Фон'}], 'picture': [self.stroke(7)]})
        self.assertEqual(answer.status_code, 400)
        self.assertEqual(Work.objects.get(pk=self.pk).picture, [])

    def test_work_without_layers_still_opens(self):
        # Работы, нарисованные до появления слоёв, лежат целиком в основе.
        self.assertEqual(self.save({'picture': [self.stroke()]}).status_code, 200)
        opened = self.client.get(reverse('work', args=[self.pk])).json()
        self.assertEqual(opened['layers'], [])
        self.assertEqual(len(opened['picture']), 1)

    def test_broken_layers_refused(self):
        wrong = [
            'слои',
            [{'id': 0, 'title': '   '}],
            [{'id': 0, 'title': 'Фон'}, {'id': 0, 'title': 'Кот'}],
            [{'id': -1, 'title': 'Фон'}],
            [{'id': '0', 'title': 'Фон'}],
            [{'id': 0, 'title': 'Фон', 'hidden': 'да'}],
            [{'id': n, 'title': 'Слой'} for n in range(Work.LAYER_LIMIT + 1)],
        ]
        for layers in wrong:
            with self.subTest(layers=layers):
                self.assertEqual(self.save({'layers': layers}).status_code, 400)
        self.assertEqual(Work.objects.get(pk=self.pk).layers, [])

    def test_layer_titles_are_tidied(self):
        self.save({'layers': [{'id': 0, 'title': '  Тени   кота  '}]})
        self.assertEqual(Work.objects.get(pk=self.pk).layers[0]['title'], 'Тени кота')

    def test_picture_alone_checks_against_stored_layers(self):
        # Слои сохранились раньше — новые штрихи сверяем с ними, а не с пустотой.
        self.save({'layers': [{'id': 2, 'title': 'Кот'}]})
        self.assertEqual(self.save({'picture': [self.stroke(2)]}).status_code, 200)
        self.assertEqual(self.save({'picture': [self.stroke(5)]}).status_code, 400)


class BrushAndFillTests(TestCase):
    """Кисти и заливка: сервер принимает только то, что умеет нарисовать paint.js."""

    def setUp(self):
        self.room = Room.objects.create()
        self.url = reverse('strokes', args=[self.room.code])
        self.client.get(reverse('room', args=[self.room.code]))

    def post(self, data):
        return self.client.post(self.url, {'client_id': str(uuid4()), 'data': data}, content_type='application/json')

    def line(self, **extra):
        return {'color': '#5350b9', 'width': 6, 'points': [[0.2, 0.3], [0.6, 0.7]], **extra}

    def test_every_offered_brush_is_accepted(self):
        # Список на панели и список в проверке — один и тот же, разойтись им негде.
        for name, _ in BRUSH_LIST:
            with self.subTest(brush=name):
                self.assertEqual(self.post(self.line(brush=name)).status_code, 201)

    def test_unknown_brush_refused(self):
        # Чужое имя кисти означало бы штрих, который у соседа нарисуется иначе.
        for name in ['аэрограф', 'brush; drop', 42, ['brush']]:
            with self.subTest(brush=name):
                self.assertEqual(self.post(self.line(brush=name)).status_code, 400)

    def test_fill_is_an_ordinary_stroke(self):
        answer = self.post({'color': '#488775', 'width': 6, 'fill': True, 'points': [[0.5, 0.5]]})
        self.assertEqual(answer.status_code, 201)
        self.assertTrue(Stroke.objects.get().data['fill'])

    def test_fill_flag_must_be_a_flag(self):
        self.assertEqual(self.post(self.line(fill='да')).status_code, 400)

    def test_strokes_drawn_before_brushes_still_pass(self):
        # У нарисованного раньше поля кисти нет, и это не повод его отвергать.
        self.assertEqual(self.post(self.line()).status_code, 201)
        self.assertEqual(self.post(self.line(brush=None)).status_code, 201)

    def test_toolbar_offers_the_brushes(self):
        for url in [reverse('solo'), reverse('room', args=[self.room.code]), reverse('play', args=[self.room.code])]:
            with self.subTest(url=url):
                page = self.client.get(url)
                self.assertContains(page, 'id="brush"')
                self.assertContains(page, 'Распылитель')
                self.assertContains(page, 'data-tool="fill"')


class PresenceNameTests(TestCase):
    """Имя в кружке не должно мигать «без имени», пока человек в комнате."""

    def setUp(self):
        self.room = Room.objects.create()
        self.url = reverse('strokes', args=[self.room.code])
        self.client.get(reverse('room', args=[self.room.code]))
        self.client.post(reverse('name', args=[self.room.code]), {'name': 'Полина'}, content_type='application/json')

    def mine(self):
        return [row for row in self.client.get(self.url).json()['people'] if row['mine']][0]

    def test_name_holds_while_drawing(self):
        self.assertEqual(self.mine()['name'], 'Полина')

    def test_name_survives_a_lapse_in_presence(self):
        # Вкладку свернули, отметка выпала из окна присутствия — но строка в базе
        # осталась, и её имя, а не пустота, должно вернуться в ближайшем опросе.
        Participant.objects.update(last_seen=timezone.now() - timedelta(minutes=5))
        self.assertEqual(self.mine()['name'], 'Полина')
        self.assertEqual(Participant.objects.get().name, 'Полина')

    def test_account_and_avatar_survive_a_lapse_too(self):
        person = User.objects.create_user('anya', password='karakuli-2026')
        Avatar.objects.create(user=person, picture=AvatarTests.PICTURE)
        signed = Client()
        signed.force_login(person)
        signed.get(reverse('room', args=[self.room.code]))
        signed.post(reverse('name', args=[self.room.code]), {'name': 'anya'}, content_type='application/json')
        Participant.objects.filter(user=person).update(last_seen=timezone.now() - timedelta(minutes=5))
        row = [item for item in signed.get(self.url).json()['people'] if item['mine']][0]
        self.assertEqual(row['name'], 'anya')
        self.assertEqual(row['account'], 'anya')
        self.assertIn('/people/anya.png', row['avatar'])

    def test_brand_new_participant_has_no_name_yet(self):
        # А вот у только что зашедшего имени и правда нет — и придумывать его нечем.
        guest = Client()
        guest.get(reverse('room', args=[self.room.code]))
        row = [item for item in guest.get(self.url).json()['people'] if item['mine']][0]
        self.assertEqual(row['name'], '')


class LiveStrokeTests(TestCase):
    """Незаконченный штрих: сосед видит линию, пока её ведут, а не после."""

    def setUp(self):
        self.room = Room.objects.create()
        self.url = reverse('strokes', args=[self.room.code])
        self.client.get(reverse('room', args=[self.room.code]))
        self.code = str(uuid4())

    def send(self, points, client=None):
        return (client or self.client).post(self.url, {
            'client_id': self.code,
            'data': {'color': '#5350b9', 'width': 6, 'points': points},
        }, content_type='application/json')

    def friend(self):
        other = Client()
        other.get(reverse('room', args=[self.room.code]))
        return other

    def test_growing_stroke_reaches_the_others(self):
        watcher = self.friend()
        self.send([[0.1, 0.1], [0.2, 0.2]])
        seen = watcher.get(self.url).json()
        self.assertEqual(len(seen['strokes'][0]['data']['points']), 2)
        # Рука ведёт дальше — сосед получает продолжение той же линии, а не вторую.
        self.send([[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]])
        after = watcher.get(f"{self.url}?after={seen['strokes'][0]['id']}&rev={seen['rev']}").json()
        self.assertEqual(after['strokes'], [])
        self.assertEqual(len(after['changes']), 1)
        self.assertEqual(len(after['changes'][0]['data']['points']), 3)
        self.assertEqual(Stroke.objects.count(), 1)

    def test_shorter_piece_does_not_overwrite_a_longer_one(self):
        # Кусочки могут доехать не по порядку, и короткий не должен затирать длинный.
        self.send([[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]])
        self.send([[0.1, 0.1]])
        self.assertEqual(len(Stroke.objects.get().data['points']), 3)

    def test_stranger_cannot_rewrite_someone_elses_stroke(self):
        self.send([[0.1, 0.1], [0.2, 0.2]])
        self.send([[0.9, 0.9], [0.8, 0.8], [0.7, 0.7]], client=self.friend())
        self.assertEqual(Stroke.objects.get().data['points'], [[0.1, 0.1], [0.2, 0.2]])

    def test_old_strokes_are_closed_for_writing(self):
        self.send([[0.1, 0.1], [0.2, 0.2]])
        Stroke.objects.update(created_at=timezone.now() - timedelta(minutes=5))
        self.send([[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]])
        self.assertEqual(len(Stroke.objects.get().data['points']), 2)

    def test_repeat_after_a_hiccup_still_does_not_duplicate(self):
        self.send([[0.1, 0.1], [0.2, 0.2]])
        self.send([[0.1, 0.1], [0.2, 0.2]])
        self.assertEqual(Stroke.objects.count(), 1)


class LeaveRoomTests(TestCase):
    """Выход из комнаты: место освобождается сразу, рисунок остаётся."""

    def setUp(self):
        self.room = Room.objects.create()
        self.url = reverse('leave_room', args=[self.room.code])
        self.client.get(reverse('room', args=[self.room.code]))
        self.client.post(reverse('name', args=[self.room.code]), {'name': 'Полина'}, content_type='application/json')
        self.client.post(reverse('strokes', args=[self.room.code]), {
            'client_id': str(uuid4()), 'data': {'color': '#5350b9', 'width': 6, 'points': [[0.2, 0.3]]},
        }, content_type='application/json')

    def test_leaving_frees_the_seat_and_keeps_the_drawing(self):
        self.assertEqual(self.client.post(self.url).status_code, 302)
        self.assertEqual(Participant.objects.count(), 0)
        self.assertEqual(Stroke.objects.count(), 1)

    def test_room_needs_the_link_again_after_leaving(self):
        self.client.post(self.url)
        # Ключ комнаты снят с сессии: без перехода по ссылке рисовать уже нельзя.
        answer = self.client.post(reverse('strokes', args=[self.room.code]), {
            'client_id': str(uuid4()), 'data': {'color': '#5350b9', 'width': 6, 'points': [[0.1, 0.1]]},
        }, content_type='application/json')
        self.assertEqual(answer.status_code, 403)
        self.client.get(reverse('room', args=[self.room.code]))
        self.assertEqual(self.client.get(reverse('strokes', args=[self.room.code])).status_code, 200)

    def test_others_stop_seeing_the_one_who_left(self):
        watcher = Client()
        watcher.get(reverse('room', args=[self.room.code]))
        self.assertIn('Полина', watcher.get(reverse('strokes', args=[self.room.code])).json()['names'])
        self.client.post(self.url)
        self.assertNotIn('Полина', watcher.get(reverse('strokes', args=[self.room.code])).json()['names'])

    def test_leaving_is_a_post(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_button_is_on_the_room_page(self):
        page = self.client.get(reverse('room', args=[self.room.code]))
        self.assertContains(page, self.url)
        self.assertNotContains(self.client.get(reverse('solo')), '/leave/')


class HiddenTabPresenceTests(TestCase):
    """Свёрнутая вкладка: человек не рисует, но из комнаты не выходил."""

    def setUp(self):
        self.room = Room.objects.create()
        self.beat_url = reverse('beat', args=[self.room.code])
        self.strokes_url = reverse('strokes', args=[self.room.code])
        self.client.get(reverse('room', args=[self.room.code]))

    def test_beat_keeps_the_seat(self):
        self.client.get(self.strokes_url)
        mine = self.client.session['participant']
        watcher = Client()
        watcher.get(reverse('room', args=[self.room.code]))
        Participant.objects.filter(code=mine).update(last_seen=timezone.now() - timedelta(minutes=2))
        self.assertEqual(watcher.get(self.strokes_url).json()['online'], 1)
        self.assertEqual(self.client.post(self.beat_url).status_code, 200)
        self.assertEqual(watcher.get(self.strokes_url).json()['online'], 2)

    def test_a_short_pause_is_not_a_departure(self):
        """Окно присутствия шире шага отметки: пара потерянных ничего не решает."""
        self.client.get(self.strokes_url)
        watcher = Client()
        watcher.get(reverse('room', args=[self.room.code]))
        Participant.objects.filter(code=self.client.session['participant']).update(
            last_seen=timezone.now() - timedelta(seconds=30))
        self.assertEqual(watcher.get(self.strokes_url).json()['online'], 2)

    def test_a_pause_without_beats_still_ends_the_seat(self):
        """Закрытый браузер отметок не шлёт — место должно освободиться само."""
        self.client.get(self.strokes_url)
        watcher = Client()
        watcher.get(reverse('room', args=[self.room.code]))
        Participant.objects.filter(code=self.client.session['participant']).update(
            last_seen=timezone.now() - timedelta(minutes=2))
        self.assertEqual(watcher.get(self.strokes_url).json()['online'], 1)

    def test_beat_needs_the_link(self):
        stranger = Client()
        self.assertEqual(stranger.post(self.beat_url).status_code, 403)

    def test_beat_is_a_post(self):
        self.assertEqual(self.client.get(self.beat_url).status_code, 405)

    def test_beat_carries_neither_strokes_nor_people(self):
        """Вся суть отметки в том, что она короткая: иначе проще было бы опрашивать."""
        self.assertEqual(self.client.post(self.beat_url).json(), {'ok': True})

    def test_page_knows_where_to_beat(self):
        page = self.client.get(reverse('room', args=[self.room.code]))
        self.assertContains(page, self.beat_url)
        self.assertNotContains(self.client.get(reverse('solo')), '/beat/')


class StepsPlacementTests(TestCase):
    """Отмена штриха стоит выше списка слоёв: список растёт, кнопки — нет."""

    def test_steps_come_before_the_layers(self):
        room = Room.objects.create()
        page = self.client.get(reverse('room', args=[room.code])).content.decode()
        self.assertLess(page.index('id="undo"'), page.index('id="layers"'))
        solo = self.client.get(reverse('solo')).content.decode()
        self.assertLess(solo.index('id="undo"'), solo.index('id="layers"'))


class AddressLimitTests(TestCase):
    """Счёт попыток по адресу: кем посетитель назвался и сколько ему можно."""

    def setUp(self):
        cache.clear()

    def test_the_header_is_trusted_only_from_our_own_nginx(self):
        """Иначе счётчик обходится выдуманным адресом в заголовке."""
        from django.test import RequestFactory
        from drawing.limits import address
        outside = RequestFactory().get('/', REMOTE_ADDR='203.0.113.9', HTTP_X_REAL_IP='10.0.0.1')
        self.assertEqual(address(outside), '203.0.113.9')
        behind = RequestFactory().get('/', REMOTE_ADDR='127.0.0.1', HTTP_X_REAL_IP='10.0.0.1')
        self.assertEqual(address(behind), '10.0.0.1')

    def test_a_named_address_cannot_unlock_the_login(self):
        User.objects.create_user('polina', password='draw-verse-pass')
        url = reverse('login')
        for _ in range(11):
            self.client.post(url, {'username': 'polina', 'password': 'wrong'}, REMOTE_ADDR='203.0.113.9')
        # Соединение не наше, поэтому заголовок ничего не решает: замок держится.
        answer = self.client.post(
            url, {'username': 'polina', 'password': 'wrong'},
            REMOTE_ADDR='203.0.113.9', HTTP_X_REAL_IP='198.51.100.7')
        self.assertEqual(answer.status_code, 429)
        # А с другого адреса вход по-прежнему открыт: заперт был не аккаунт.
        other = Client()
        self.assertEqual(other.post(url, {'username': 'polina', 'password': 'draw-verse-pass'},
                                    REMOTE_ADDR='198.51.100.7').status_code, 302)

    def signup(self, name, ip='203.0.113.9'):
        return self.client.post(reverse('register'), {
            'username': name, 'password1': 'draw-verse-pass', 'password2': 'draw-verse-pass',
            'email': f'{name}@example.ru',
        }, REMOTE_ADDR=ip)

    def test_accounts_from_one_address_run_out(self):
        """Каждый аккаунт — письмо с подтверждением, и поток их стоит денег."""
        for number in range(5):
            self.client.logout()
            self.assertEqual(self.signup(f'person{number}').status_code, 302)
        self.client.logout()
        self.assertEqual(self.signup('person5').status_code, 429)
        self.assertFalse(User.objects.filter(username='person5').exists())
        # Сосед из другой сети ни при чём.
        self.client.logout()
        self.assertEqual(self.signup('gost', ip='198.51.100.7').status_code, 302)

    def test_a_mistyped_form_costs_nothing(self):
        """Опечатка не должна тратить чужую попытку с того же адреса."""
        for _ in range(8):
            answer = self.client.post(reverse('register'), {
                'username': 'polina', 'password1': 'draw-verse-pass', 'password2': 'другой',
            }, REMOTE_ADDR='203.0.113.9')
            self.assertEqual(answer.status_code, 200)
        self.assertEqual(self.signup('polina').status_code, 302)

    def test_a_flood_of_rooms_is_refused_with_a_page_not_with_json(self):
        """Отказ читает человек, а не программа: кнопку нажимают браузером."""
        for _ in range(30):
            Client().post('/rooms/create/', REMOTE_ADDR='203.0.113.9')
        answer = Client().post('/rooms/create/', REMOTE_ADDR='203.0.113.9')
        self.assertEqual(answer.status_code, 429)
        self.assertEqual(answer['Content-Type'].split(';')[0], 'text/html')
        self.assertContains(answer, 'Комнат набралось много', status_code=429)

    def test_rooms_from_one_address_run_out(self):
        made = 0
        for _ in range(31):
            # Пауза в сессии здесь мешала бы: считаем именно адрес.
            self.client.session.pop('room_created', None)
            fresh = Client()
            if fresh.post('/rooms/create/', REMOTE_ADDR='203.0.113.9').status_code == 302:
                made += 1
        self.assertEqual(made, 30)
        self.assertEqual(Client().post('/rooms/create/', REMOTE_ADDR='198.51.100.7').status_code, 302)


class SecondGameTests(TestCase):
    """Ещё одна игра в той же комнате: раньше под неё заводили новую."""

    PICTURE = [{'color': '#5350b9', 'width': 6, 'points': [[0.2, 0.2], [0.7, 0.6]]}]

    def setUp(self):
        cache.clear()
        self.room = Room.objects.create(title='Игра')
        self.people = {}
        for name in ['Аня', 'Петя', 'Кот']:
            client = Client()
            client.get(reverse('room', args=[self.room.code]))
            self.people[name] = client

    def url(self, suffix=''):
        names = {'': 'game', 'join': 'game_join', 'start': 'game_start', 'hand-in': 'game_hand_in',
                 'albums': 'game_albums', 'again': 'game_again'}
        return reverse(names[suffix], args=[self.room.code])

    def join(self, name):
        return self.people[name].post(self.url('join'), {'name': name}, content_type='application/json')

    def look(self, name):
        """Заглянуть в игру. Заодно отмечает, что человек ещё в комнате."""
        return self.people[name].get(self.url()).json()

    def hand_in(self, name, step):
        body = {'text': f'шаг {step}'} if step % 2 == 0 else {'picture': self.PICTURE}
        return self.people[name].post(self.url('hand-in'), body, content_type='application/json')

    def play_a_whole_game(self):
        for name in self.people:
            self.join(name)
        self.people['Аня'].post(self.url('start'))
        for step in range(len(self.people)):
            for name in self.people:
                self.hand_in(name, step)
        self.assertEqual(Game.objects.get().state, 'done')

    def everyone_looks(self):
        for name in self.people:
            self.look(name)

    def test_a_second_game_starts_at_the_same_table(self):
        self.play_a_whole_game()
        self.everyone_looks()
        answer = self.people['Аня'].post(self.url('again'))
        self.assertEqual(answer.status_code, 200)
        state = answer.json()
        self.assertEqual(state['state'], 'lobby')
        self.assertEqual(state['round'], 2)
        self.assertEqual([person['name'] for person in state['players']], ['Аня', 'Петя', 'Кот'])
        self.assertEqual(Entry.objects.count(), 0)
        self.assertEqual(Room.objects.count(), 1, 'ради новой игры больше не нужна новая комната')

    def test_the_old_chains_go_when_the_table_is_called_back(self):
        """Они показываются ровно до того, как позовут играть снова."""
        self.play_a_whole_game()
        self.assertEqual(self.people['Аня'].get(self.url('albums')).status_code, 200)
        self.everyone_looks()
        self.people['Аня'].post(self.url('again'))
        self.assertEqual(self.people['Аня'].get(self.url('albums')).status_code, 409)

    def test_only_the_host_calls_the_table_back(self):
        self.play_a_whole_game()
        self.everyone_looks()
        self.assertEqual(self.people['Петя'].post(self.url('again')).status_code, 403)
        self.assertEqual(Game.objects.get().state, 'done')

    def test_not_while_a_game_is_running(self):
        for name in self.people:
            self.join(name)
        self.people['Аня'].post(self.url('start'))
        self.assertEqual(self.people['Аня'].post(self.url('again')).status_code, 409)

    def test_whoever_left_loses_the_seat(self):
        """Ушедшему альбом достался бы всё равно, и вся цепочка вышла бы пустой."""
        self.play_a_whole_game()
        self.look('Аня')
        self.look('Кот')
        state = self.people['Аня'].post(self.url('again')).json()
        self.assertEqual([person['name'] for person in state['players']], ['Аня', 'Кот'])
        # Места считаются подряд: по номеру места ищут, чей альбом сейчас у кого,
        # и дырка в нумерации перепутала бы всех со всеми.
        self.assertEqual(sorted(Player.objects.values_list('seat', flat=True)), [0, 1])

    def test_a_lost_host_hands_the_table_over(self):
        """Иначе стол заперт навсегда: ведущий закрыл вкладку, а звать некому."""
        self.play_a_whole_game()
        self.look('Петя')
        self.look('Кот')
        answer = self.people['Петя'].post(self.url('again'))
        self.assertEqual(answer.status_code, 200)
        self.assertTrue(answer.json()['host'])
        self.assertEqual([person['name'] for person in answer.json()['players']], ['Петя', 'Кот'])

    def test_a_stranger_cannot_call_the_table_back(self):
        self.play_a_whole_game()
        self.everyone_looks()
        self.assertEqual(Client().post(self.url('again')).status_code, 403)

    def test_the_second_game_plays_through(self):
        self.play_a_whole_game()
        self.everyone_looks()
        self.people['Аня'].post(self.url('again'))
        for name in self.people:
            self.join(name)
        self.assertEqual(self.people['Аня'].post(self.url('start')).status_code, 200)
        for step in range(len(self.people)):
            for name in self.people:
                self.hand_in(name, step)
        self.assertEqual(Game.objects.get().state, 'done')
        chains = self.people['Аня'].get(self.url('albums')).json()['albums']
        self.assertEqual(len(chains), 3)
        # Девять клеток — ровно одна игра: от прошлой не осталось ни одной.
        self.assertEqual(Entry.objects.count(), 9)
        self.assertFalse(any(cell['missed'] for chain in chains for cell in chain['cells']))

    def test_sitting_in_the_game_keeps_you_in_the_room(self):
        """Игровая страница комнату не опрашивает, а человек из неё не выходил."""
        self.join('Аня')
        self.look('Аня')
        self.assertEqual(Participant.objects.filter(room=self.room).count(), 1)
        Participant.objects.update(last_seen=timezone.now() - timedelta(minutes=5))
        stale = Participant.objects.get().last_seen
        self.look('Аня')
        self.assertGreater(Participant.objects.get().last_seen, stale)

    def test_the_button_is_on_the_game_page(self):
        page = self.people['Аня'].get(reverse('play', args=[self.room.code]))
        self.assertContains(page, self.url('again'))
        self.assertContains(page, 'Сыграть ещё')

class PaletteTests(TestCase):
    """Быстрые цвета. Их выбирали по образцу, и меняться сами они не должны."""

    QUICK = ['#1d9e75', '#d85a30', '#7f77dd', '#ef9f27', '#3e5ec6',
             '#de7bae', '#85bee8', '#33312b', '#f4be82']

    def colours(self, page):
        return re.findall(r'data-color="(#[0-9a-f]{6})"', page.content.decode())

    def test_the_canvas_offers_the_nine(self):
        self.assertEqual(self.colours(self.client.get(reverse('solo'))), self.QUICK)

    def test_the_room_offers_the_same_nine(self):
        room = Room.objects.create()
        page = self.client.get(reverse('room', args=[room.code]))
        self.assertEqual(self.colours(page), self.QUICK)

    def test_the_game_offers_the_same_nine(self):
        """Рисуют в игре тем же самым — разный набор сбивал бы с толку."""
        room = Room.objects.create()
        page = self.client.get(reverse('play', args=[room.code]))
        self.assertEqual(self.colours(page), self.QUICK)

    def test_the_pen_starts_on_one_of_them(self):
        """Иначе кольцо выбранного не стоит нигде, и непонятно, чем рисуешь."""
        page = self.client.get(reverse('solo')).content.decode()
        start = re.search(r'id="color"[^>]*value="(#[0-9a-f]{6})"', page).group(1)
        self.assertIn(start, self.QUICK)


class ToolRailTests(TestCase):
    """Инструменты стоят рядом с холстом, а настройки — на полке под ним."""

    def page(self):
        return self.client.get(reverse('solo')).content.decode()

    def test_tools_and_colours_come_before_the_canvas(self):
        page = self.page()
        self.assertLess(page.index('class="tool-grid"'), page.index('id="canvas"'))
        self.assertLess(page.index('class="swatches"'), page.index('id="canvas"'))

    def test_the_settings_wait_below(self):
        """Рядом с холстом они вытягивали панель вниз и отжимали сам холст."""
        page = self.page()
        self.assertLess(page.index('id="canvas"'), page.index('class="deck"'))
        for control in ('id="brush"', 'id="width"', 'id="alpha"', 'id="layers"'):
            self.assertLess(page.index('class="deck"'), page.index(control))

class GameBrushTests(TestCase):
    """Рисуют в игре тем же, чем на холсте: разный набор инструментов сбивает."""

    def setUp(self):
        cache.clear()
        self.room = Room.objects.create()
        self.people = {}
        for name in ['Аня', 'Петя']:
            client = Client()
            client.get(reverse('room', args=[self.room.code]))
            self.people[name] = client

    def test_the_game_offers_density_as_well(self):
        page = self.people['Аня'].get(reverse('play', args=[self.room.code]))
        self.assertContains(page, 'id="alpha"')
        self.assertContains(page, 'Плотность')

    def reach_the_drawing_step(self):
        for name, client in self.people.items():
            client.post(reverse('game_join', args=[self.room.code]),
                        {'name': name}, content_type='application/json')
        self.people['Аня'].post(reverse('game_start', args=[self.room.code]))
        for client in self.people.values():
            client.post(reverse('game_hand_in', args=[self.room.code]),
                        {'text': 'фраза'}, content_type='application/json')
        self.assertEqual(Game.objects.get().state, 'drawing')

    def test_a_faint_drawing_is_taken_and_kept_faint(self):
        """Плотность едет в самом штрихе — и холст, и сервер её уже понимали."""
        self.reach_the_drawing_step()
        faint = [{'color': '#1d9e75', 'width': 8, 'alpha': 0.3, 'points': [[0.2, 0.2], [0.6, 0.5]]}]
        answer = self.people['Аня'].post(reverse('game_hand_in', args=[self.room.code]),
                                         {'picture': faint}, content_type='application/json')
        self.assertEqual(answer.status_code, 200)
        kept = Entry.objects.exclude(picture=None).get()
        self.assertEqual(kept.picture[0]['alpha'], 0.3)

    def test_a_drawing_thinner_than_allowed_is_refused(self):
        """Предел тот же, что и на холсте: совсем прозрачного штриха не бывает."""
        self.reach_the_drawing_step()
        ghost = [{'color': '#1d9e75', 'width': 8, 'alpha': 0, 'points': [[0.2, 0.2], [0.6, 0.5]]}]
        answer = self.people['Аня'].post(reverse('game_hand_in', args=[self.room.code]),
                                         {'picture': ghost}, content_type='application/json')
        self.assertEqual(answer.status_code, 400)


class EmailSignInTests(TestCase):
    """Вход по почте. Адрес помнят лучше имени — особенно раз в месяц."""

    def setUp(self):
        cache.clear()
        self.anya = User.objects.create_user('anya', 'Anya@Example.RU', 'karakuli-2026')

    def enter(self, who, password='karakuli-2026'):
        return self.client.post(reverse('login'), {'username': who, 'password': password})

    def signed_in(self):
        return self.client.session.get('_auth_user_id')

    def test_the_name_still_works(self):
        self.assertEqual(self.enter('anya').status_code, 302)
        self.assertEqual(self.signed_in(), str(self.anya.pk))

    def test_the_address_works_in_any_case(self):
        """Почту пишут как придётся, а хранится она как записали при регистрации."""
        self.assertEqual(self.enter('anya@example.ru').status_code, 302)
        self.assertEqual(self.signed_in(), str(self.anya.pk))

    def test_the_login_page_says_both_are_accepted(self):
        self.assertContains(self.client.get(reverse('login')), 'Имя или почта')

    def test_a_wrong_password_is_still_a_wrong_password(self):
        self.assertEqual(self.enter('anya@example.ru', 'не-тот-пароль').status_code, 200)
        self.assertIsNone(self.signed_in())

    def test_an_unknown_address_lets_nobody_in(self):
        self.assertEqual(self.enter('никого@example.ru').status_code, 200)
        self.assertIsNone(self.signed_in())

    def test_a_switched_off_account_stays_switched_off(self):
        User.objects.filter(pk=self.anya.pk).update(is_active=False)
        self.assertEqual(self.enter('anya@example.ru').status_code, 200)
        self.assertIsNone(self.signed_in())

    def test_an_unknown_name_still_costs_a_password_check(self):
        """Промах должен стоить столько же, сколько попадание.

        Django на несуществующее имя нарочно хеширует пароль впустую: иначе
        отказ приходит заметно быстрее, и по времени ответа можно собрать
        список тех, кто здесь зарегистрирован. Поиск по почте не должен этого
        отменять — ненайденное уходит дальше как есть, а не превращается в None.
        """
        with patch.object(User, 'set_password') as spent:
            self.assertIsNone(authenticate(username='никого@example.ru', password='x'))
        self.assertTrue(spent.called)

    def test_a_name_that_looks_like_a_stranger_address_wins(self):
        """Имя важнее почты.

        Имя пользователя может содержать «@», то есть выглядеть как чужой
        адрес. Будь почта важнее, хозяин такого имени перестал бы входить —
        вместо него входил бы владелец адреса.
        """
        twin = User.objects.create_user('anya@example.ru', 'twin@example.ru', 'другой-пароль-2026')
        self.assertEqual(self.enter('anya@example.ru', 'другой-пароль-2026').status_code, 302)
        self.assertEqual(self.signed_in(), str(twin.pk))

    def test_two_accounts_on_one_address_keep_to_their_names(self):
        """Регистрация такого больше не допускает, а старые записи бывают."""
        User.objects.create_user('petya', 'anya@example.ru', 'karakuli-2026')
        self.assertEqual(self.enter('anya@example.ru').status_code, 200)
        self.assertIsNone(self.signed_in())
        self.assertEqual(self.enter('petya').status_code, 302)

    def test_an_account_without_an_address_is_not_reachable_by_an_empty_one(self):
        User.objects.create_user('кот', '', 'karakuli-2026')
        self.assertEqual(EmailOrUsername.name_for(''), '')
        self.assertEqual(EmailOrUsername.name_for(None), '')


class GameInviteTests(TestCase):
    """Команду собирают в лобби — там же должно быть и «позвать друга»."""

    def setUp(self):
        cache.clear()
        self.anya = User.objects.create_user('anya', 'anya@example.ru', 'karakuli-2026')
        self.petya = User.objects.create_user('petya', 'petya@example.ru', 'karakuli-2026')
        for person in (self.anya, self.petya):
            EmailCheck.objects.create(user=person, confirmed=True)
        self.room = Room.objects.create()
        self.client.force_login(self.anya)

    def befriend(self):
        Friendship.objects.create(from_user=self.anya, to_user=self.petya, accepted=True)

    def page(self):
        return self.client.get(reverse('play', args=[self.room.code]))

    def test_the_lobby_offers_to_call_a_friend(self):
        self.befriend()
        page = self.page()
        self.assertContains(page, 'Позвать друга')
        self.assertContains(page, 'id="call-friend"')
        self.assertContains(page, '<option value="petya">')
        self.assertContains(page, reverse('invite', args=[self.room.code]))

    def test_without_friends_there_is_nothing_to_offer(self):
        self.assertNotContains(self.page(), 'id="call-friend"')

    def test_unconfirmed_mail_cannot_call_anyone(self):
        """Тот же порядок, что и на холсте: сперва подтверди почту."""
        self.befriend()
        EmailCheck.objects.filter(user=self.anya).update(confirmed=False)
        self.assertNotContains(self.page(), 'id="call-friend"')

    def test_the_call_from_the_game_page_reaches_the_friend(self):
        """Ключ доступа к комнате тот же, что у холста, — открытая страница игры."""
        self.befriend()
        self.page()
        answer = self.client.post(reverse('invite', args=[self.room.code]),
                                  {'username': 'petya'}, content_type='application/json')
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(Invite.objects.get().to_user, self.petya)


class MailOverResendTests(TestCase):
    """Отправка через API Resend: у бокса по-прежнему закрыты почтовые порты."""

    def setUp(self):
        self.backend = ResendBackend()

    def letter(self):
        return EmailMessage('Привет', 'Текст письма', 'Draw Verse <no-reply@drawverse.ru>', ['anya@example.ru'])

    def answer(self, body):
        """Подсовываем ответ API вместо настоящего запроса."""
        fake = MagicMock()
        fake.read.return_value = json.dumps(body).encode()
        fake.__enter__.return_value = fake
        return fake

    @override_settings(RESEND_API_KEY='ключ')
    def test_letter_turns_into_an_api_call(self):
        with patch('urllib.request.urlopen', return_value=self.answer({'id': 'письмо-1'})) as call:
            self.assertEqual(self.backend.send_messages([self.letter()]), 1)
        ask = call.call_args[0][0]
        self.assertEqual(ask.full_url, 'https://api.resend.com/emails')
        self.assertEqual(ask.headers['Authorization'], 'Bearer ключ')
        payload = json.loads(ask.data.decode())
        self.assertEqual(payload['to'], ['anya@example.ru'])
        self.assertEqual(payload['from'], 'Draw Verse <no-reply@drawverse.ru>')
        self.assertEqual(payload['subject'], 'Привет')
        self.assertEqual(payload['text'], 'Текст письма')

    @override_settings(RESEND_API_KEY='ключ')
    def test_an_answer_without_an_identifier_is_not_a_delivery(self):
        """На удачу Resend отвечает одним идентификатором письма.

        Проверять больше нечего, и потому проверить его надо: пустой ответ
        иначе сошёл бы за отправленное письмо, и человек ждал бы ссылку зря.
        """
        with patch('urllib.request.urlopen', return_value=self.answer({})):
            with self.assertRaises(RuntimeError):
                self.backend.send_messages([self.letter()])

    def refuse(self, code, body):
        """Отказ API вместо настоящего запроса — с телом, как у живого сервиса."""
        refusal = urllib.error.HTTPError('u', code, 'x', {}, io.BytesIO(json.dumps(body).encode()))
        with patch('urllib.request.urlopen', side_effect=refusal):
            with self.assertRaises(RuntimeError) as caught:
                self.backend.send_messages([self.letter()])
        return str(caught.exception)

    @override_settings(RESEND_API_KEY='ключ')
    def test_an_unverified_domain_explains_itself(self):
        # Самый частый отказ Resend: кабинет заведён, ключ верный, а домен в
        # DNS ещё не подтверждён — и письма не уходят никуда.
        said = self.refuse(403, {'statusCode': 403, 'name': 'validation_error',
                                 'message': 'The drawverse.ru domain is not verified. '
                                            'Please, add and verify your domain on https://resend.com/domains'})
        self.assertIn('DKIM', said)

    @override_settings(RESEND_API_KEY='ключ')
    def test_a_refusal_does_not_repeat_what_the_service_said(self):
        """В отказе Resend бывает адрес получателя, а сообщение может уехать в журнал.

        Подсказку по телу всё же выбираем: она наша собственная и ничьих
        адресов не содержит.
        """
        said = self.refuse(403, {'statusCode': 403, 'name': 'validation_error',
                                 'message': 'You can only send testing emails to your own '
                                            'email address (anya@example.ru)'})
        self.assertNotIn('anya@example.ru', said)
        self.assertIn('Подтверди домен', said)

    @override_settings(RESEND_API_KEY='ключ')
    def test_a_refused_key_points_at_the_key(self):
        said = self.refuse(401, {'statusCode': 401, 'name': 'validation_error', 'message': 'API key is invalid'})
        self.assertIn('re_', said)

    @override_settings(RESEND_API_KEY='')
    def test_missing_key_is_reported(self):
        with self.assertRaisesMessage(RuntimeError, 'RESEND_API_KEY'):
            self.backend.send_messages([self.letter()])

    @override_settings(RESEND_API_KEY='ключ', EMAIL_BACKEND='drawing.mail.ResendBackend',
                       DEFAULT_FROM_EMAIL='Draw Verse <no-reply@drawverse.ru>')
    def test_registration_letter_goes_through_the_api(self):
        with patch('urllib.request.urlopen', return_value=self.answer({'id': 'письмо-1'})) as call:
            self.client.post('/accounts/register/', {
                'username': 'petya', 'email': 'petya@example.ru',
                'password1': 'karakuli-2026', 'password2': 'karakuli-2026',
            })
        payload = json.loads(call.call_args[0][0].data.decode())
        self.assertEqual(payload['to'], ['petya@example.ru'])
        self.assertIn('accounts/confirm/', payload['text'])
