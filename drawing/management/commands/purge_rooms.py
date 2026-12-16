from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone
from drawing.models import Invite, Participant, Room


class Command(BaseCommand):
    help = 'Удаляет комнаты без активности и забытых участников.'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=30, help='Сколько дней комната живёт без рисования.')

    def handle(self, *args, **options):
        days = options['days']
        if days < 1:
            self.stderr.write('Срок жизни комнаты — не меньше одного дня.')
            return
        edge = timezone.now() - timedelta(days=days)
        rooms, _ = Room.objects.filter(last_active_at__lt=edge).delete()
        people, _ = Participant.objects.filter(last_seen__lt=timezone.now() - timedelta(days=1)).delete()
        calls, _ = Invite.objects.filter(created_at__lt=timezone.now() - timedelta(days=7)).delete()
        self.stdout.write(f'Удалено комнат со штрихами: {rooms}. Забытых участников: {people}. Старых приглашений: {calls}.')
