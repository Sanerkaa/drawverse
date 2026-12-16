from django.apps import AppConfig


class DrawingConfig(AppConfig):
    name = 'drawing'

    def ready(self):
        # Проверки регистрируются самим фактом ввоза модуля.
        from . import checks  # noqa: F401
