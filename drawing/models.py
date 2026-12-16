import uuid
from datetime import timedelta
from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Room(models.Model):
    code = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    title = models.CharField(max_length=60, default='Наша мастерская')
    created_at = models.DateTimeField(auto_now_add=True)
    revision = models.PositiveIntegerField(default=0)
    last_active_at = models.DateTimeField(default=timezone.now)


class Layer(models.Model):
    """Личный слой участника в комнате: своими слоями распоряжается только владелец.

    Высота слоя общая для всех — по ней собирается общий порядок отрисовки,
    поэтому чужие рисунки не перепрыгивают через твои и наоборот.
    """

    LIMIT = 8

    room = models.ForeignKey(Room, on_delete=models.CASCADE)
    owner = models.UUIDField()
    title = models.CharField(max_length=40, default='Слой')
    # Порядок снизу вверх. Без уникальности: перестановка — это обмен значениями.
    position = models.PositiveIntegerField(default=0)
    hidden = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=['room', 'position']), models.Index(fields=['room', 'owner'])]
        ordering = ['position', 'id']


class Stroke(models.Model):
    room = models.ForeignKey(Room, on_delete=models.CASCADE)
    layer = models.ForeignKey('Layer', on_delete=models.CASCADE, null=True)
    client_id = models.UUIDField()
    data = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    author = models.UUIDField(null=True)
    hidden = models.BooleanField(default=False)
    # Ревизия комнаты, в которой штрих в последний раз убрали или вернули.
    state_rev = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['room', 'client_id'], name='unique_room_stroke')]
        indexes = [models.Index(fields=['room', 'id']), models.Index(fields=['room', 'state_rev'])]


class Avatar(models.Model):
    """Картинка профиля — PNG-data-адрес, как предпросмотр работы.

    Файлового хранилища у нас нет, а картинка маленькая: браузер ужимает её до
    96×96 перед отправкой. Так аватар переживает переезд сервера вместе с базой.
    """

    SIDE = 96
    LIMIT = 80_000

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='avatar')
    picture = models.TextField()
    updated_at = models.DateTimeField(default=timezone.now)


class Participant(models.Model):
    room = models.ForeignKey(Room, on_delete=models.CASCADE)
    code = models.UUIDField()
    name = models.CharField(max_length=24, blank=True)
    # Аккаунт нужен только ради аватара: рисовать можно и без него.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    last_seen = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['room', 'code'], name='unique_room_participant')]
        indexes = [models.Index(fields=['room', 'last_seen'])]


class Friendship(models.Model):
    """Одна строка на пару. Пока accepted=False — это заявка от from_user к to_user."""

    from_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='sent_requests')
    to_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='received_requests')
    accepted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['from_user', 'to_user'], name='unique_friendship'),
            models.CheckConstraint(condition=~Q(from_user=models.F('to_user')), name='no_self_friendship'),
        ]
        indexes = [models.Index(fields=['to_user', 'accepted'])]

    @staticmethod
    def between(user, other):
        return Friendship.objects.filter(
            Q(from_user=user, to_user=other) | Q(from_user=other, to_user=user)
        ).first()

    @staticmethod
    def friends_of(user):
        """Друзья — это принятые заявки в обе стороны; pk нужен, чтобы дружбу можно было убрать."""
        rows = Friendship.objects.filter(Q(from_user=user) | Q(to_user=user), accepted=True).select_related(
            'from_user', 'to_user', 'from_user__avatar', 'to_user__avatar')
        pairs = [{'person': row.to_user if row.from_user_id == user.pk else row.from_user, 'pk': row.pk} for row in rows]
        return sorted(pairs, key=lambda pair: pair['person'].username.lower())


class EmailCheck(models.Model):
    """Подтверждение почты: одна строка на пользователя, ссылка живёт сутки."""

    LIFETIME = timedelta(days=1)

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='email_check')
    confirmed = models.BooleanField(default=False)
    token = models.CharField(max_length=64, blank=True)
    sent_at = models.DateTimeField(null=True)

    def fresh(self):
        return self.sent_at is not None and timezone.now() - self.sent_at <= self.LIFETIME

    @staticmethod
    def confirmed_for(user):
        """Заведённые до появления проверки почты считаются подтверждёнными: строки у них нет."""
        if not user.is_authenticated:
            return False
        row = getattr(user, 'email_check', None)
        return row is None or row.confirmed


class Invite(models.Model):
    """Приглашение друга в комнату: одна строка на пару «кого зовут» и «куда»."""

    from_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='sent_invites')
    to_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='received_invites')
    room = models.ForeignKey(Room, on_delete=models.CASCADE)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['to_user', 'room'], name='unique_invite')]
        indexes = [models.Index(fields=['to_user', '-created_at'])]


class Game(models.Model):
    """Испорченный телефон в комнате: альбом каждого игрока обходит всех по кругу."""

    LOBBY, PHRASE, DRAWING, DONE = 'lobby', 'phrase', 'drawing', 'done'
    SEATS = 10
    PHRASE_SECONDS = 60
    DRAWING_SECONDS = 150

    room = models.OneToOneField(Room, on_delete=models.CASCADE)
    state = models.CharField(max_length=10, default=LOBBY)
    # Какая это по счёту игра в комнате. Стол один и тот же, поэтому номер —
    # единственное, чем партии отличаются друг от друга: по нему страница
    # понимает, что её позвали в новую, и не тащит в неё прошлые черновики.
    round = models.PositiveIntegerField(default=1)
    step = models.PositiveIntegerField(default=0)
    steps_total = models.PositiveIntegerField(default=0)
    deadline = models.DateTimeField(null=True)
    host = models.UUIDField()
    created_at = models.DateTimeField(default=timezone.now)

    @staticmethod
    def kind_of(step):
        """Чётные шаги — слова, нечётные — рисунок по предыдущему шагу."""
        return Game.PHRASE if step % 2 == 0 else Game.DRAWING

    def seats(self):
        return list(self.players.order_by('seat'))

    def holder(self, album, step):
        """Кто занимается этим альбомом на этом шаге."""
        return (album + step) % max(1, self.players.count())

    def album_for(self, seat, step):
        """Обратная задача: какой альбом достался игроку на этом шаге."""
        return (seat - step) % max(1, self.players.count())


class Player(models.Model):
    game = models.ForeignKey(Game, on_delete=models.CASCADE, related_name='players')
    participant = models.UUIDField()
    name = models.CharField(max_length=24)
    seat = models.PositiveIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['game', 'participant'], name='unique_player')]
        ordering = ['seat']


class Entry(models.Model):
    """Одна клетка альбома: либо фраза, либо рисунок."""

    game = models.ForeignKey(Game, on_delete=models.CASCADE, related_name='entries')
    album = models.PositiveIntegerField()
    step = models.PositiveIntegerField()
    author = models.ForeignKey(Player, on_delete=models.CASCADE, null=True)
    text = models.CharField(max_length=120, blank=True)
    picture = models.JSONField(null=True)
    missed = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['game', 'album', 'step'], name='unique_entry')]
        ordering = ['album', 'step']


class Work(models.Model):
    """Рисунок с личного холста, сохранённый в аккаунт.

    Полный список штрихов нужен для правки, а уменьшенная картинка — чтобы
    галерея открывалась быстро и не тянула все рисунки целиком.
    """

    LIMIT = 100
    STROKE_LIMIT = 4000
    PREVIEW_LIMIT = 300_000
    MIN_SIDE, MAX_SIDE = 400, 3000
    LAYER_LIMIT = Layer.LIMIT

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='works')
    title = models.CharField(max_length=60, default='Без названия')
    width = models.PositiveIntegerField(default=1200)
    height = models.PositiveIntegerField(default=800)
    picture = models.JSONField(default=list)
    # Слои снизу вверх: [{id, title, hidden}]. У штриха лежит id его слоя, и у
    # работ, нарисованных до появления слоёв, его просто нет — они целиком внизу.
    layers = models.JSONField(default=list)
    preview = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=['owner', '-updated_at'])]
        ordering = ['-updated_at']


class Visit(models.Model):
    """Комната, в которой человек был. Нужна, чтобы найти старые рисунки и игры."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='visits')
    room = models.ForeignKey(Room, on_delete=models.CASCADE)
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'room'], name='unique_visit')]
        indexes = [models.Index(fields=['user', '-last_seen'])]
        ordering = ['-last_seen']


class Brush(models.Model):
    """Своя кисть из мастерской: имя и набор чисел, по которым кладётся след.

    Сами числа едут в каждом штрихе, а здесь они лежат только затем, чтобы
    кисть нашлась завтра и с другого устройства. Поэтому у комнаты о кистях и
    не спрашивают: сосед рисует чужой след, ничего о кисти не зная.
    """

    LIMIT = 12
    TITLE_LIMIT = 40

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='brushes')
    title = models.CharField(max_length=TITLE_LIMIT)
    recipe = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        # Имя — то, чем кисть выбирают в списке, и двух одинаковых там быть не
        # должно: сохранение под занятым именем меняет ту же кисть.
        constraints = [models.UniqueConstraint(fields=['owner', 'title'], name='one_brush_title_per_owner')]
        ordering = ['created_at']
