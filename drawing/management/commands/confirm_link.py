"""Ссылка подтверждения почты для одного аккаунта.

Нужна, пока письма не уходят наружу: хостер закрывает исходящий SMTP, и
подтверждение приходится выдавать руками. Команду запускает владелец сервера.
"""

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from drawing.accounts import fresh_token


class Command(BaseCommand):
    help = 'Печатает свежую ссылку подтверждения почты для аккаунта'

    def add_arguments(self, parser):
        parser.add_argument('username')
        parser.add_argument('--site', default='https://drawverse.ru', help='адрес сайта без косой черты в конце')

    def handle(self, *args, **options):
        user = User.objects.filter(username=options['username']).first()
        if user is None:
            raise CommandError(f'Аккаунта {options["username"]} нет.')
        row = fresh_token(user)
        if row.confirmed:
            self.stdout.write(f'Почта {user.email} уже подтверждена.')
            return
        # Ссылка живёт сутки и срабатывает один раз.
        self.stdout.write(f'{options["site"]}{reverse("confirm_email", args=[row.token])}')
