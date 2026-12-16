from django.conf import settings


def search(request):
    """Коды, которыми Вебмастер и Search Console проверяют, что сайт наш.

    Ставятся строкой в .env: код выдаёт кабинет поисковика, и ради него не
    нужно ни править шаблон, ни выкладывать код заново.
    """
    return {
        'verify_google': settings.GOOGLE_SITE_VERIFICATION,
        'verify_yandex': settings.YANDEX_VERIFICATION,
    }
