"""Аккаунты и друзья. Рисовать по-прежнему можно и без входа."""

import json
import re
import secrets
from datetime import timedelta
from django import forms
from django.contrib.auth import login as sign_in, logout as sign_out
from django.contrib.auth.decorators import login_required
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, SetPasswordForm, UserCreationForm
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from .limits import count, seen, too_many
from .mail import deliver_account_mail
from django.db import IntegrityError
from django.http import JsonResponse
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from .models import Avatar, EmailCheck, Friendship, Invite, Visit

FAILS_ALLOWED = 10
FAIL_WINDOW = timedelta(minutes=10)
RESEND_PAUSE = timedelta(minutes=1)
# Форму «забыл пароль» видно всем, и письмо она шлёт на любой адрес. Без счётчика
# ею можно засыпать чужой ящик, поэтому с одного адреса — несколько писем в час.
RESETS_ALLOWED = 5
RESET_WINDOW = timedelta(hours=1)
# Каждый новый аккаунт — письмо с подтверждением, то есть расход почтовой квоты
# и повод попасть в спам-листы. Сессию для этого заводить не нужно, поэтому
# считаем по адресу.
SIGNUPS_ALLOWED = 5
SIGNUP_WINDOW = timedelta(hours=1)


class SignUpForm(UserCreationForm):
    email = forms.EmailField(label='Почта')

    class Meta(UserCreationForm.Meta):
        fields = ('username', 'email')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Подсказки Django длиннее самой формы. Правила проверки прежние —
        # короче только то, что читает человек; остальное скажет ошибка.
        self.fields['username'].help_text = ''
        self.fields['password1'].help_text = 'Не короче восьми символов и не только цифры.'
        self.fields['password2'].help_text = ''

    def clean_email(self):
        value = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise forms.ValidationError('На эту почту уже заведён аккаунт.')
        return value


def fresh_token(user):
    """Выдаёт свежую ссылку подтверждения. Прежняя после этого не работает."""
    row, _ = EmailCheck.objects.get_or_create(user=user)
    if row.confirmed:
        return row
    row.token = secrets.token_urlsafe(32)
    row.sent_at = timezone.now()
    row.save(update_fields=['token', 'sent_at'])
    return row


def send_confirmation(request, user):
    """Выдаёт свежую ссылку и шлёт письмо."""
    row = fresh_token(user)
    if row.confirmed:
        return row
    link = request.build_absolute_uri(reverse('confirm_email', args=[row.token]))
    letter = '\n'.join([
        f'Привет, {user.username}!',
        '',
        'Чтобы подтвердить почту, открой ссылку:',
        link,
        '',
        'Ссылка работает сутки. Если аккаунт заводил кто-то другой, просто не отвечай на это письмо.',
    ])
    # Падение почтового сервера не должно ронять регистрацию: письмо можно выслать повторно.
    delivered = deliver_account_mail('Подтверди почту — Draw Verse', letter, user.email)
    request.session['mail_delivery_failed'] = not delivered
    return row


class SignInForm(AuthenticationForm):
    """Та же форма входа, только в поле имени принимается и почта."""

    error_messages = dict(AuthenticationForm.error_messages,
                          invalid_login='Не сходится: проверь пароль, раскладку и заглавные буквы. '
                                        'В первом поле годится и имя, и почта.')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].label = 'Имя или почта'
        # Браузеру всё равно, что внутри, но подсказать ему стоит: с «username»
        # он предложит сохранённое и для имени, и для адреса.
        self.fields['username'].widget.attrs['autocomplete'] = 'username'


class ForgotForm(forms.Form):
    email = forms.EmailField(label='Почта')


class NewPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Подсказка та же, что при регистрации: правила не менялись.
        self.fields['new_password1'].help_text = 'Не короче восьми символов и не только цифры.'
        self.fields['new_password2'].help_text = ''


def send_reset(request, user):
    """Ссылка на новый пароль.

    Токен считается из нынешнего хеша пароля, поэтому после смены он перестаёт
    работать сам — хранить его негде и незачем, и вторым разом не воспользуешься.
    """
    link = request.build_absolute_uri(reverse('reset_password', args=[
        urlsafe_base64_encode(force_bytes(user.pk)),
        default_token_generator.make_token(user),
    ]))
    letter = '\n'.join([
        f'Привет, {user.username}!',
        '',
        'Кто-то просил новый пароль для Draw Verse. Если это ты, открой ссылку:',
        link,
        '',
        'Ссылка работает сутки и только один раз. Если ты ничего не просил, просто',
        'не отвечай на это письмо: пароль останется прежним.',
    ])
    return deliver_account_mail('Новый пароль — Draw Verse', letter, user.email)


@require_http_methods(['GET', 'POST'])
def forgot_password(request):
    """Просьба прислать ссылку на смену пароля."""
    form = ForgotForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        address = form.cleaned_data['email'].strip().lower()
        if not too_many('reset-asks', request, RESETS_ALLOWED, RESET_WINDOW):
            for user in User.objects.filter(email__iexact=address, is_active=True):
                send_reset(request, user)
        # Ответ одинаковый, есть такая почта у нас или нет: иначе форма
        # превращается в способ узнать, кто здесь зарегистрирован.
        return render(request, 'forgot.html', {'sent': True, 'email': address})
    return render(request, 'forgot.html', {'form': form})


@require_http_methods(['GET', 'POST'])
def reset_password(request, uid, token):
    """Смена пароля по ссылке из письма."""
    try:
        person = User.objects.filter(pk=urlsafe_base64_decode(uid).decode(), is_active=True).first()
    except (ValueError, TypeError, UnicodeDecodeError, OverflowError):
        person = None
    if person is None or not default_token_generator.check_token(person, token):
        return render(request, 'reset.html', {'expired': True}, status=404)
    form = NewPasswordForm(person, request.POST or None)
    if request.method == 'POST' and form.is_valid():
        form.save()
        # По ссылке из письма проходит только хозяин ящика — заодно и подтверждение.
        EmailCheck.objects.filter(user=person).update(confirmed=True, token='')
        # Метка в адресе, а не в сессии: смена пароля разлогинивает, и сессия
        # вместе с отметкой пропала бы ровно перед тем, как её показать.
        return redirect(f"{reverse('login')}?reset=1")
    return render(request, 'reset.html', {'form': form, 'person': person})


PICTURE = re.compile(r'^data:image/png;base64,[A-Za-z0-9+/=]+$')


@login_required
@require_POST
def set_avatar(request):
    """Принимает картинку профиля. Браузер ужимает её до 96×96 перед отправкой."""
    try:
        picture = json.loads(request.body or b'{}').get('picture', '')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректные данные.'}, status=400)
    if picture == '':
        Avatar.objects.filter(user=request.user).delete()
        return JsonResponse({'avatar': ''})
    if not isinstance(picture, str) or len(picture) > Avatar.LIMIT or PICTURE.fullmatch(picture) is None:
        return JsonResponse({'error': 'Картинка не принята: нужен PNG поменьше.'}, status=400)
    Avatar.objects.update_or_create(user=request.user, defaults={'picture': picture, 'updated_at': timezone.now()})
    return JsonResponse({'avatar': reverse('avatar', args=[request.user.username])})


def locked_out(request):
    return seen('login-fails', request) >= FAILS_ALLOWED


def note_failure(request):
    count('login-fails', request, FAIL_WINDOW)


@require_http_methods(['GET', 'POST'])
def register(request):
    if request.user.is_authenticated:
        return redirect('friends')
    form = SignUpForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        # Считаем только удачные попытки: опечатка в форме не должна тратить
        # чужую возможность завести аккаунт с того же адреса.
        if too_many('signups', request, SIGNUPS_ALLOWED, SIGNUP_WINDOW):
            return render(request, 'register.html', {'form': form, 'crowded': True}, status=429)
        user = form.save()
        sign_in(request, user)
        send_confirmation(request, user)
        return redirect('friends')
    return render(request, 'register.html', {'form': form})


@require_http_methods(['GET', 'POST'])
def enter(request):
    if request.user.is_authenticated:
        return redirect('friends')
    # Пароли перебирают автоматикой, поэтому после десяти промахов адрес ждёт.
    if request.method == 'POST' and locked_out(request):
        return render(request, 'login.html', {'form': SignInForm(), 'locked': True}, status=429)
    form = SignInForm(request, data=request.POST or None)
    if request.method == 'POST':
        if form.is_valid():
            sign_in(request, form.get_user())
            return redirect(request.POST.get('next') or 'friends')
        note_failure(request)
    return render(request, 'login.html', {
        'form': form,
        'next': request.GET.get('next', ''),
        'reset': request.GET.get('reset') == '1',
    })


@require_POST
def leave(request):
    sign_out(request)
    return redirect('home')


@login_required
@require_http_methods(['GET'])
def friends(request):
    confirmed = EmailCheck.confirmed_for(request.user)
    query = request.GET.get('q', '').strip()[:150]
    found = []
    if query and confirmed:
        known = set()
        for row in Friendship.objects.filter(Q(from_user=request.user) | Q(to_user=request.user)):
            known.add(row.from_user_id)
            known.add(row.to_user_id)
        known.add(request.user.pk)
        found = list(User.objects.filter(username__icontains=query).exclude(pk__in=known).exclude(email_check__confirmed=False).select_related('avatar')[:10])
    return render(request, 'friends.html', {
        'invites': Invite.objects.filter(to_user=request.user).select_related('from_user', 'room').order_by('-created_at')[:20],
        'confirmed': confirmed,
        'mail_delivery_failed': request.session.get('mail_delivery_failed', False),
        # Сообщение о подтверждении показываем один раз — сразу после перехода по ссылке.
        'just_confirmed': request.session.pop('just_confirmed', False),
        'email': request.user.email,
        'friends': Friendship.friends_of(request.user),
        'incoming': Friendship.objects.filter(to_user=request.user, accepted=False).select_related('from_user'),
        'outgoing': Friendship.objects.filter(from_user=request.user, accepted=False).select_related('to_user'),
        'found': found,
        'query': query,
    })


@login_required
@require_POST
def add_friend(request):
    if not EmailCheck.confirmed_for(request.user):
        return redirect('friends')
    username = request.POST.get('username', '').strip()
    other = User.objects.filter(username=username).first()
    if other is None or other == request.user:
        return redirect('friends')
    existing = Friendship.between(request.user, other)
    if existing:
        # Встречная заявка — значит, люди уже согласны: сразу дружим.
        if not existing.accepted and existing.to_user_id == request.user.pk:
            Friendship.objects.filter(pk=existing.pk).update(accepted=True)
        return redirect('friends')
    try:
        Friendship.objects.create(from_user=request.user, to_user=other)
    except IntegrityError:
        pass
    return redirect('friends')


@login_required
@require_POST
def ask_friend(request):
    """Заявка из комнаты: там нажимают на кружок и ждут ответа на той же странице."""
    if not EmailCheck.confirmed_for(request.user):
        return JsonResponse({'error': 'Сначала подтверди почту — письмо со ссылкой уже отправлено.'}, status=403)
    try:
        username = json.loads(request.body or b'{}').get('username', '')
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректные данные.'}, status=400)
    other = User.objects.filter(username=username).first()
    if other is None or other == request.user:
        return JsonResponse({'error': 'Такого человека нет.'}, status=404)
    if not EmailCheck.confirmed_for(other):
        return JsonResponse({'error': 'Он ещё не подтвердил почту.'}, status=409)
    existing = Friendship.between(request.user, other)
    if existing and existing.accepted:
        return JsonResponse({'state': f'{other.username} и так у тебя в друзьях.'})
    if existing:
        # Встречная заявка — значит, люди уже согласны: сразу дружим.
        if existing.to_user_id == request.user.pk:
            Friendship.objects.filter(pk=existing.pk).update(accepted=True)
            return JsonResponse({'state': f'Теперь вы друзья с {other.username}.'})
        return JsonResponse({'state': f'{other.username} уже получил заявку — ждём ответа.'})
    try:
        Friendship.objects.create(from_user=request.user, to_user=other)
    except IntegrityError:
        pass
    return JsonResponse({'state': f'{other.username} получит заявку на странице друзей.'})


@login_required
@require_POST
def answer_request(request, pk):
    if not EmailCheck.confirmed_for(request.user):
        return redirect('friends')
    row = get_object_or_404(Friendship, pk=pk, to_user=request.user, accepted=False)
    if request.POST.get('action') == 'accept':
        Friendship.objects.filter(pk=row.pk).update(accepted=True)
    else:
        row.delete()
    return redirect('friends')


@login_required
@require_POST
def drop_friend(request, pk):
    """Убрать можно и друга, и собственную неотвеченную заявку."""
    row = get_object_or_404(Friendship, Q(from_user=request.user) | Q(to_user=request.user), pk=pk)
    row.delete()
    return redirect('friends')


@require_http_methods(['GET'])
def confirm_email(request, token):
    row = EmailCheck.objects.filter(token=token).select_related('user').first()
    if row is None or not row.fresh():
        return render(request, 'confirmed.html', {'expired': True}, status=404)
    EmailCheck.objects.filter(pk=row.pk).update(confirmed=True, token='')
    # Страница друзей поздравит ещё раз: ссылку часто открывают в другом окне.
    request.session['just_confirmed'] = True
    return render(request, 'confirmed.html', {'person': row.user})


@login_required
@require_POST
def resend_confirmation(request):
    row = getattr(request.user, 'email_check', None)
    # Кнопку можно нажимать много раз подряд, но письмо уходит не чаще раза в минуту.
    if row and not row.confirmed and (row.sent_at is None or timezone.now() - row.sent_at >= RESEND_PAUSE):
        send_confirmation(request, request.user)
    return redirect('friends')


@login_required
@require_POST
def hide_invite(request, pk):
    get_object_or_404(Invite, pk=pk, to_user=request.user).delete()
    return redirect('friends')


@login_required
@require_GET
def rooms_history(request):
    """Комнаты, в которых человек рисовал: тут же видно, играли в них или нет."""
    visits = request.user.visits.select_related('room')[:60]
    rows = []
    for visit in visits:
        game = getattr(visit.room, 'game', None)
        rows.append({
            'room': visit.room,
            'last_seen': visit.last_seen,
            'strokes': visit.room.stroke_set.filter(hidden=False).count(),
            'game': None if game is None else game.state,
        })
    return render(request, 'rooms.html', {'rows': rows})


@login_required
@require_http_methods(['GET', 'POST'])
def profile(request):
    """Пока в профиле только смена пароля и состояние почты."""
    form = PasswordChangeForm(request.user, request.POST or None)
    changed = False
    if request.method == 'POST' and form.is_valid():
        form.save()
        # Иначе смена пароля выкинет тебя же из аккаунта.
        update_session_auth_hash(request, form.user)
        form = PasswordChangeForm(request.user)
        changed = True
    return render(request, 'profile.html', {
        'form': form,
        'changed': changed,
        'confirmed': EmailCheck.confirmed_for(request.user),
        'avatar': getattr(request.user, 'avatar', None),
    })
