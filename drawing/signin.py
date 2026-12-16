"""Вход по имени или по почте.

Django ищет человека только по имени пользователя. Адрес помнят лучше имени —
особенно те, кто заходит раз в месяц, — поэтому в том же поле принимаем и его,
а до проверки пароля доводим уже имя.
"""

from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import User
from django.db.models import Q


class EmailOrUsername(ModelBackend):
    """Тот же ModelBackend, только введённое сначала приводится к имени.

    Всё остальное — проверка пароля, отказ выключенным, холостое хеширование
    для несуществующего имени — остаётся родительским. Холостое хеширование
    важно: без него несуществующее имя отвечает заметно быстрее существующего,
    и по времени ответа можно собирать список тех, кто здесь зарегистрирован.
    Поэтому имя, которое ни к кому не привело, передаётся дальше как есть, а не
    превращается в None: родитель должен дойти до своей пустой проверки.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None:
            username = kwargs.get(User.USERNAME_FIELD)
        kwargs.pop(User.USERNAME_FIELD, None)
        return super().authenticate(request, username=self.name_for(username), password=password, **kwargs)

    @staticmethod
    def name_for(typed):
        """Имя, под которым искать. Почта — запасной ход, имя всегда важнее."""
        typed = (typed or '').strip()
        # Имя пользователя может содержать «@», так что одно это ещё не почта.
        # Но если собаки нет, искать по почте точно незачем — и незачем ходить
        # в базу лишний раз на каждый вход.
        if '@' not in typed:
            return typed
        found = list(User.objects.filter(Q(username=typed) | Q(email__iexact=typed))[:3])
        if any(person.get_username() == typed for person in found):
            return typed
        owners = [person for person in found if person.email.lower() == typed.lower()]
        # Два аккаунта на один адрес — наследство записей, заведённых до того,
        # как регистрация стала это запрещать. Выбирать за человека, кого из
        # них пустить, нельзя: такие входят по имени, как и раньше.
        return owners[0].get_username() if len(owners) == 1 else typed
