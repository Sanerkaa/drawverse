"""Пробное письмо: говорит, куда оно ушло и обо что споткнулось.

Нужна после правки почтовых настроек — иначе о поломке узнаёшь только по
жалобе человека, который не дождался ссылки. Обычная отправка в проекте
молчит о сбоях нарочно, чтобы падение почты не роняло регистрацию.
"""

import socket
import ssl
from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Отправляет пробное письмо и подробно сообщает результат'

    def add_arguments(self, parser):
        parser.add_argument('address', help='кому отправляем')

    def handle(self, *args, **options):
        address = options['address']
        self.stdout.write(f'Отправляем через {settings.EMAIL_BACKEND}')
        if any(name in settings.EMAIL_BACKEND for name in ('console', 'filebased', 'dummy')):
            raise CommandError('Этот backend не доставляет письма. Настрой drawing.mail.ResendBackend и выполни manage.py mailcheck.')
        elif 'Resend' in settings.EMAIL_BACKEND:
            # У почты по HTTP нет ни хоста, ни порта: показывать smtp-строки было бы враньём.
            key = getattr(settings, 'RESEND_API_KEY', '')
            self.stdout.write(f'Адрес API {settings.RESEND_URL}')
            self.stdout.write(f'Ключ {"задан" if key else "НЕ ЗАДАН"}, отправитель {settings.DEFAULT_FROM_EMAIL}')
        elif 'Unisender' in settings.EMAIL_BACKEND:
            key = getattr(settings, 'UNISENDER_KEY', '')
            self.stdout.write(f'Адрес API {settings.UNISENDER_URL}')
            self.stdout.write(f'Ключ {"задан" if key else "НЕ ЗАДАН"}, отправитель {settings.DEFAULT_FROM_EMAIL}')
        elif settings.EMAIL_HOST:
            self.stdout.write(f'Сервер {settings.EMAIL_HOST}:{settings.EMAIL_PORT}, от имени {settings.DEFAULT_FROM_EMAIL}')
        try:
            sent = send_mail(
                'Проверка почты — Draw Verse',
                'Если письмо дошло, подтверждение адреса тоже будет доходить.',
                None, [address], fail_silently=False,
            )
        except (OSError, socket.timeout, ssl.SSLError) as error:
            # Закрытый порт выглядит именно так: соединение не открылось.
            raise CommandError(f'Не дошло: {error}. Похоже, исходящий SMTP закрыт или адрес сервера неверный.')
        except Exception as error:
            raise CommandError(f'Не дошло: {type(error).__name__}: {error}')
        if sent != 1:
            raise CommandError('Письмо не принято сервером: backend вернул 0.')
        self.stdout.write(f'Письмо принято сервером ({sent} шт.). Проверь ящик {address}, заодно и папку «спам».')
