"""Что видит поисковик: описания открытых страниц и закрытость всего личного."""

import re
from django.test import TestCase, override_settings
from django.urls import reverse
from .models import Room


def robots_of(html):
    found = re.search(r'<meta name="robots" content="([^"]+)">', html)
    return found.group(1) if found else None


class SearchTests(TestCase):
    def page(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_public_pages_carry_description_and_are_indexed(self):
        for name in ['home', 'solo', 'brushes']:
            html = self.page(reverse(name))
            with self.subTest(name):
                self.assertIsNone(robots_of(html), 'открытую страницу нельзя прятать от поиска')
                self.assertRegex(html, r'<meta name="description" content="[^"]{50,}">')
                self.assertIn(f'<link rel="canonical" href="http://testserver{reverse(name)}">', html)

    def test_room_is_hidden_from_search(self):
        # Ссылка на комнату — ключ к ней: в выдаче она открыла бы комнату кому угодно.
        room = Room.objects.create(title='Тайная')
        for url in [reverse('room', args=[room.code]), reverse('play', args=[room.code])]:
            html = self.page(url)
            with self.subTest(url):
                self.assertEqual(robots_of(html), 'noindex')
                self.assertNotIn('rel="canonical"', html)

    def test_private_pages_are_hidden_by_default(self):
        self.assertEqual(robots_of(self.page(reverse('login'))), 'noindex')

    def test_robots_points_to_sitemap(self):
        response = self.client.get('/robots.txt')
        self.assertEqual(response['Content-Type'], 'text/plain; charset=utf-8')
        text = response.content.decode()
        self.assertIn('Disallow: /api/', text)
        self.assertIn('Sitemap: http://testserver/sitemap.xml', text)

    def test_sitemap_lists_only_public_pages(self):
        response = self.client.get('/sitemap.xml')
        self.assertEqual(response['Content-Type'], 'application/xml; charset=utf-8')
        text = response.content.decode()
        self.assertTrue(text.startswith('<?xml'))
        self.assertEqual(re.findall(r'<loc>([^<]+)</loc>', text), [
            'http://testserver/', 'http://testserver/solo/', 'http://testserver/brushes/'])

    def test_verification_codes_come_from_settings(self):
        html = self.page(reverse('home'))
        self.assertNotIn('verification', html)
        with override_settings(YANDEX_VERIFICATION='ya123', GOOGLE_SITE_VERIFICATION='go456'):
            html = self.page(reverse('home'))
        self.assertIn('<meta name="yandex-verification" content="ya123">', html)
        self.assertIn('<meta name="google-site-verification" content="go456">', html)
