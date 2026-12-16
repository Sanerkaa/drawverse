"""Read-only diagnostics for the configured transactional mail account."""
import json
import urllib.request
import urllib.error
from email.utils import parseaddr
from urllib.parse import urlsplit
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Проверить подключение почтового сервиса и домен отправителя, ничего не отправляя'

    def handle(self, *args, **options):
        if settings.EMAIL_BACKEND == 'drawing.mail.ResendBackend':
            return self.resend()
        if settings.EMAIL_BACKEND == 'drawing.mail.UnisenderBackend':
            return self.unisender()
        raise CommandError('Проверять нечего: нужен DJANGO_EMAIL_BACKEND=drawing.mail.ResendBackend '
                           'или drawing.mail.UnisenderBackend.')

    def our_domain(self):
        return parseaddr(settings.DEFAULT_FROM_EMAIL)[1].rsplit('@', 1)[-1]

    def fetch(self, request, service, note=''):
        """Ответ сервиса. Ключ в сообщения об ошибке не попадает — он в заголовке."""
        try:
            with urllib.request.urlopen(request, timeout=settings.EMAIL_TIMEOUT) as answer:
                return json.loads(answer.read())
        except urllib.error.HTTPError as error:
            raise CommandError(f'{service} вернул HTTP {error.code}. Проверь ключ и права API.{note}') from None
        except (OSError, ValueError):
            raise CommandError(f'Не удалось получить ответ {service}. Проверь доступность HTTPS.') from None

    def resend(self):
        if not settings.RESEND_API_KEY:
            raise CommandError('Не задан RESEND_API_KEY.')
        endpoint = urlsplit(settings.RESEND_URL)
        if endpoint.scheme != 'https' or endpoint.hostname != 'api.resend.com':
            raise CommandError('Неизвестный API endpoint. Используй официальный https://api.resend.com/emails.')
        # Адрес списка доменов лежит рядом с адресом отправки, поэтому берём его
        # оттуда же: одна настройка вместо двух, которые можно рассогласовать.
        where = settings.RESEND_URL.rsplit('/', 1)[0] + '/domains'
        answer = self.fetch(urllib.request.Request(
            where, headers={'Authorization': f'Bearer {settings.RESEND_API_KEY}'}), 'Resend')
        self.stdout.write(f'API: {endpoint.hostname}; отправитель: {settings.DEFAULT_FROM_EMAIL}')
        mine = self.our_domain()
        rows = answer.get('data', [])
        for row in rows:
            here = ' ← наш' if row.get('name') == mine else ''
            self.stdout.write(f"Домен {row.get('name')}: {row.get('status')}{here}")
        if not any(row.get('name') == mine for row in rows):
            # Самый частый отказ Resend — именно этот, и вопрос «а почему» стоит
            # закрыть заранее: письма с неподтверждённого домена просто не уйдут.
            self.stdout.write(f'Домена {mine} в кабинете нет — с него письма не уйдут.')
        self.stdout.write('Писем не отправлено. Стоимость и лимиты тарифа проверь в кабинете.')

    def unisender(self):
        if not settings.UNISENDER_KEY:
            raise CommandError('Не задан UNISENDER_KEY.')
        endpoint = urlsplit(settings.UNISENDER_URL)
        if endpoint.scheme != 'https' or endpoint.hostname not in ('go1.unisender.ru', 'go2.unisender.ru', 'goapi.unisender.ru'):
            raise CommandError('Неизвестный API endpoint. Используй официальный HTTPS endpoint Unisender Go.')
        base = settings.UNISENDER_URL.rsplit('/email/', 1)[0]

        def api(method, payload):
            answer = self.fetch(urllib.request.Request(
                base + '/' + method + '.json', data=json.dumps(payload).encode(),
                headers={'Content-Type': 'application/json', 'X-API-KEY': settings.UNISENDER_KEY}), 'Unisender',
                ' Заодно зону: ключ от go1 в go2 не работает, и наоборот.')
            if answer.get('status') != 'success':
                raise CommandError('Unisender отклонил запрос. Проверь настройки аккаунта.')
            return answer

        info = api('system/info', {})
        domain = self.our_domain()
        domains = api('domain/list', {'domain': domain, 'limit': 10, 'offset': 0})
        self.stdout.write(f'API: {endpoint.hostname}; отправитель: {settings.DEFAULT_FROM_EMAIL}')
        for row in domains.get('domains', []):
            self.stdout.write(f"Домен {row['domain']}: подтверждение={row.get('verification-record', {}).get('status')}, DKIM={row.get('dkim', {}).get('status')}")
        accounting = info.get('accounting', {})
        for key in ('period_start', 'period_end', 'emails_included', 'emails_sent'):
            if key in accounting:
                self.stdout.write(f'{key}: {accounting[key]}')
        self.stdout.write('Писем не отправлено. Счётчики API не подтверждают стоимость и автопродление: проверь тариф в кабинете.')
