"""Отправка копии наружу: на боксе она лежит рядом с тем, что копирует.

Хранилище — любое, понимающее S3: у всех один способ положить файл и одна
подпись. Готовые библиотеки для этого большие, а нужен ровно один PUT, поэтому
подпись считается здесь же — как и отправка писем по HTTP, написанная руками по
той же причине.

Старые копии здесь не удаляются: срок жизни задаётся правилом самого хранилища.
Так ключи, которыми ходит бокс, могут только класть — взломанный бокс не сможет
стереть то, что уже уехало.
"""

import hashlib
import hmac
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlsplit
from django.conf import settings

ALGORITHM = 'AWS4-HMAC-SHA256'
SERVICE = 's3'
TIMEOUT = 60


def configured():
    return all([settings.BACKUP_ENDPOINT, settings.BACKUP_BUCKET,
                settings.BACKUP_KEY, settings.BACKUP_SECRET])


def _step(key, message):
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def signing_key(secret, stamp, region, service=SERVICE):
    """Ключ подписи: секрет, прокатанный через дату, зону и службу.

    Такой ключ годится только на один день и одну зону: утёкший из журнала он
    протухнет сам.
    """
    key = _step(f'AWS4{secret}'.encode(), stamp)
    key = _step(key, region)
    key = _step(key, service)
    return _step(key, 'aws4_request')


def authorization(method, host, path, body, when, key, secret, region):
    """Заголовки подписанного запроса: их же проверит и хранилище."""
    moment = when.strftime('%Y%m%dT%H%M%SZ')
    stamp = when.strftime('%Y%m%d')
    digest = hashlib.sha256(body).hexdigest()
    headers = {'host': host, 'x-amz-content-sha256': digest, 'x-amz-date': moment}
    signed = ';'.join(sorted(headers))
    canonical_headers = ''.join(f'{name}:{headers[name]}\n' for name in sorted(headers))
    canonical = '\n'.join([method, path, '', canonical_headers, signed, digest])
    scope = f'{stamp}/{region}/{SERVICE}/aws4_request'
    to_sign = '\n'.join([ALGORITHM, moment, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    signature = hmac.new(signing_key(secret, stamp, region), to_sign.encode(), hashlib.sha256).hexdigest()
    headers['Authorization'] = (
        f'{ALGORITHM} Credential={key}/{scope}, SignedHeaders={signed}, Signature={signature}'
    )
    return headers


def put(path, name, when=None):
    """Кладёт файл в хранилище под именем `name`. Возвращает адрес, куда лёг."""
    body = path.read_bytes()
    endpoint = settings.BACKUP_ENDPOINT.rstrip('/')
    host = urlsplit(endpoint).netloc
    # Адресация через путь: её понимают все, и имя корзины не приходится
    # вписывать в доменное имя.
    key_path = f'/{settings.BACKUP_BUCKET}/{settings.BACKUP_PREFIX.strip("/")}/{name}'.replace('//', '/')
    headers = authorization(
        'PUT', host, key_path, body, when or datetime.now(timezone.utc),
        settings.BACKUP_KEY, settings.BACKUP_SECRET, settings.BACKUP_REGION,
    )
    request = urllib.request.Request(endpoint + key_path, data=body, headers=headers, method='PUT')
    with urllib.request.urlopen(request, timeout=TIMEOUT):
        pass
    return endpoint + key_path
