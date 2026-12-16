"""Отправка писем по HTTP: через API Resend или Unisender.

У бокса закрыты все исходящие почтовые порты — 25, 465, 587 и 2525 ко всем
провайдерам, — а наружу ходит только HTTPS. Поэтому письма уходят обычным
запросом к транзакционному API, а не через smtplib.

Сервисов здесь два, потому что переезд с одного на другой — это строка в .env,
а не правка кода; работает тот, чей backend выбран DJANGO_EMAIL_BACKEND.

Библиотек ради этого не добавляем: хватает urllib из стандартной поставки.
"""

import json
import urllib.error
import urllib.request
from email.utils import parseaddr
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend


class HttpBackend(BaseEmailBackend):
    """Общее у обоих сервисов: ключ, цикл по письмам и разбор отказа.

    Письма шлём по одному: их у нас единицы, пачками слать нечего.
    """

    service = ''
    # Имя настройки с ключом — оно же попадает в текст отказа, чтобы было
    # видно, какую именно строку в .env забыли заполнить.
    setting = ''

    def send_messages(self, messages):
        key = getattr(settings, self.setting, '')
        if not key:
            # Молча не отправлять хуже, чем сказать: без ключа письма просто исчезнут.
            if not self.fail_silently:
                raise RuntimeError(f'Не задан {self.setting} — отправлять нечем.')
            return 0
        sent = 0
        for message in messages:
            if not message.recipients():
                continue
            try:
                self.deliver(message, key)
                sent += 1
            except Exception:
                if not self.fail_silently:
                    raise
        return sent

    def deliver(self, message, key):
        raise NotImplementedError

    def sender(self, message):
        """Имя и адрес отправителя — так, как их разобрал почтовый модуль."""
        return parseaddr(message.from_email or settings.DEFAULT_FROM_EMAIL)

    def ask(self, url, payload, headers):
        """Запрос к API. Причину отказа собирает наследник — она у них разная."""
        request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=settings.EMAIL_TIMEOUT) as answer:
                return json.loads(answer.read().decode())
        except urllib.error.HTTPError as error:
            # from None: в цепочке исключений незачем таскать ответ сервиса.
            raise RuntimeError(self.refusal(error)) from None

    def body_of(self, error):
        """Тело отказа — чтобы выбрать подсказку.

        Читаем осторожно: тела может не быть вовсе, и тогда вместо отказа
        сервиса мы бы получили ошибку чтения, а причина потерялась бы.
        """
        try:
            return error.read().decode()[:300]
        except Exception:
            return ''

    def refusal(self, error):
        return f'{self.service} отказал (HTTP {error.code}).'


def hint(answer):
    """Подсказка к самым частым отказам Unisender: по коду ошибки догадаться трудно."""
    if 'not found' in answer or 'code":114' in answer:
        # Кабинеты Unisender Go разнесены по зонам, и ключ чужой зоны сервер не
        # опознаёт — отвечает ровно как на выдуманный ключ. Отсюда и путаница.
        return ('\nКлюч не опознан. Первым делом проверь зону: кабинеты Unisender Go живут '
                'на go1.unisender.ru (Россия) и go2.unisender.ru (Европа), и ключ от одной '
                'зоны в другой не работает — поменяй UNISENDER_URL. Если зона верная, значит '
                'ключ от обычного Unisender: нужен из кабинета Unisender Go.')
    if 'free_tier' in answer:
        return ('\nБесплатный тариф пускает письма только на проверенные домены и адреса. '
                'Проверь условия тарифа в кабинете Unisender Go: отправка на внешние домены может потребовать платного тарифа или пробного периода.')
    if 'sender' in answer.lower():
        return '\nАдрес отправителя должен быть подтверждён в кабинете.'
    return ''


class UnisenderBackend(HttpBackend):
    """Шлёт письма через транзакционный API Unisender Go."""

    service = 'Unisender'
    setting = 'UNISENDER_KEY'

    def refusal(self, error):
        answer = self.body_of(error)
        return f'Unisender отказал ({error.code}): {answer}{hint(answer)}'

    def deliver(self, message, key):
        name, address = self.sender(message)
        payload = {'message': {
            'recipients': [{'email': who} for who in message.recipients()],
            'subject': message.subject,
            'body': {'plaintext': message.body},
            'from_email': address,
            'from_name': name or getattr(settings, 'UNISENDER_NAME', 'Draw Verse'),
            'track_links': 0,
            'track_read': 0,
        }}
        body = self.ask(settings.UNISENDER_URL, payload,
                        {'Content-Type': 'application/json', 'X-API-KEY': key})
        if body.get('status') != 'success':
            raise RuntimeError(f'Unisender не принял письмо: {body}')
        return body


def resend_hint(answer):
    """Подсказка к отказам Resend. Чаще всего дело в домене отправителя."""
    lower = answer.lower()
    if 'not verified' in lower:
        return ('\nДомен отправителя не подтверждён. Заведи его в кабинете Resend, пропиши '
                'выданные записи DKIM и SPF в DNS домена и дождись, пока кабинет покажет verified.')
    if 'testing emails' in lower or 'own email address' in lower:
        return ('\nПока домен не подтверждён, Resend пускает письма только на адрес, на который '
                'заведён кабинет. Подтверди домен — и письма пойдут всем.')
    if 'api key' in lower or 'restricted' in lower or 'unauthorized' in lower:
        return ('\nКлюч не принят. Проверь, что RESEND_API_KEY скопирован целиком (он начинается '
                'с re_) и что у него есть право отправки, а не только чтения.')
    if 'rate' in lower and 'limit' in lower:
        return '\nСлишком часто: Resend пускает несколько писем в секунду. Повтори чуть позже.'
    # Проверка «from» нарочно последняя: слово частое и в чужих отказах тоже.
    if 'validation' in lower or 'from' in lower:
        return '\nАдрес отправителя должен быть на подтверждённом домене — проверь DJANGO_FROM_EMAIL.'
    return ''


class ResendBackend(HttpBackend):
    """Шлёт письма через API Resend.

    На удачную отправку Resend присылает только идентификатор письма — ни поля
    «статус», ни чего-то ещё. Поэтому отправленным считаем ответ, в котором он
    есть: иначе пустой ответ сошёл бы за доставленное письмо.

    Тело отказа в сообщение не попадает: Resend пишет в него адрес получателя,
    а сообщение может уехать в журнал. Подсказку по телу всё же выбираем — она
    наша собственная и ничьих адресов не содержит.
    """

    service = 'Resend'
    setting = 'RESEND_API_KEY'

    def refusal(self, error):
        return f'Resend отказал (HTTP {error.code}).{resend_hint(self.body_of(error))}'

    def deliver(self, message, key):
        payload = {
            'from': message.from_email or settings.DEFAULT_FROM_EMAIL,
            'to': list(message.recipients()),
            'subject': message.subject,
            'text': message.body,
        }
        for field in ('cc', 'bcc', 'reply_to'):
            if getattr(message, field, None):
                payload[field] = getattr(message, field)
        body = self.ask(settings.RESEND_URL, payload,
                        {'Content-Type': 'application/json', 'Authorization': f'Bearer {key}',
                         'User-Agent': 'DrawVerse/1.0'})
        if not body.get('id'):
            raise RuntimeError('Resend не подтвердил приём письма.')
        return body


# Both SMTP and HTTPS delivery share the same result handling.
def deliver_account_mail(subject, body, recipient):
    import logging
    from django.core.mail import send_mail
    logger = logging.getLogger(__name__)
    if settings.EMAIL_BACKEND in (
        'django.core.mail.backends.console.EmailBackend',
        'django.core.mail.backends.filebased.EmailBackend',
        'django.core.mail.backends.dummy.EmailBackend',
    ):
        logger.warning('Account mail was not sent: a non-delivery email backend is configured.')
        return False
    try:
        delivered = send_mail(subject, body, None, [recipient], fail_silently=False) == 1
    except Exception as error:
        # Provider responses may contain addresses, credentials or reset tokens.
        logger.warning('Account mail delivery failed (%s). Run manage.py mailcheck on the server.', type(error).__name__)
        return False
    if not delivered:
        logger.warning('Account mail backend accepted zero messages.')
    return delivered
