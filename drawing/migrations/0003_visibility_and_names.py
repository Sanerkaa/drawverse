from django.db import migrations, models


def keep_hidden(apps, schema_editor):
    """Переносит отменённые штрихи в новую схему, чтобы они не вернулись на холст."""
    Stroke = apps.get_model('drawing', 'Stroke')
    for stroke in Stroke.objects.filter(hidden_rev__isnull=False).only('pk', 'hidden_rev'):
        Stroke.objects.filter(pk=stroke.pk).update(hidden=True, state_rev=stroke.hidden_rev)


def back_to_hidden_rev(apps, schema_editor):
    Stroke = apps.get_model('drawing', 'Stroke')
    for stroke in Stroke.objects.filter(hidden=True).only('pk', 'state_rev'):
        Stroke.objects.filter(pk=stroke.pk).update(hidden_rev=stroke.state_rev)


class Migration(migrations.Migration):

    dependencies = [
        ('drawing', '0002_undo_presence'),
    ]

    operations = [
        migrations.AddField(
            model_name='participant',
            name='name',
            field=models.CharField(blank=True, max_length=24),
        ),
        migrations.AddField(
            model_name='stroke',
            name='hidden',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='stroke',
            name='state_rev',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.RunPython(keep_hidden, back_to_hidden_rev),
        migrations.RemoveIndex(
            model_name='stroke',
            name='drawing_str_room_id_7e2b8f_idx',
        ),
        migrations.RemoveField(
            model_name='stroke',
            name='hidden_rev',
        ),
        migrations.AddIndex(
            model_name='stroke',
            index=models.Index(fields=['room', 'state_rev'], name='drawing_str_room_id_562f48_idx'),
        ),
    ]
