from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, MagicMock
import smtplib
from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from .mail import deliver_account_mail


class DeliveryDiagnosticsTests(TestCase):
    @override_settings(EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend')
    def test_console_is_not_reported_as_delivery(self):
        with patch('django.core.mail.send_mail') as send:
            self.assertFalse(deliver_account_mail('subject', 'secret token', 'a@example.com'))
            send.assert_not_called()
        with self.assertRaises(CommandError):
            call_command('mailtest', 'a@example.com', stdout=StringIO())

    def test_delivery_failure_is_reported_without_secrets(self):
        with patch('django.core.mail.send_mail', side_effect=RuntimeError('password=secret')):
            with self.assertLogs('drawing.mail', level='WARNING') as logs:
                self.assertFalse(deliver_account_mail('subject', 'body', 'a@example.com'))
        self.assertNotIn('password=secret', '\n'.join(logs.output))

    def test_failed_registration_email_does_not_claim_sent(self):
        with patch('drawing.mail.deliver_account_mail', return_value=False):
            # The view imports the callable, so patch that reference too.
            with patch('drawing.accounts.deliver_account_mail', return_value=False):
                result=self.client.post(reverse('register'), {'username':'mailtestuser','email':'test@example.com','password1':'Karakuli-62486!','password2':'Karakuli-62486!'})
        self.assertEqual(result.status_code,302)
        self.assertTrue(self.client.session['mail_delivery_failed'])
        self.assertContains(self.client.get(reverse('friends')), 'Письмо пока не отправлено')

    def test_forgot_page_renders(self):
        self.assertEqual(self.client.get(reverse('forgot_password')).status_code,200)
        self.assertContains(self.client.post(reverse('forgot_password'),{'email':'none@example.com'}),'Запрос принят')

    def test_zero_messages_is_failure(self):
        with patch('drawing.management.commands.mailtest.send_mail',return_value=0):
            with self.assertRaisesMessage(CommandError,'не принято'):
                call_command('mailtest','a@example.com',stdout=StringIO())

    @override_settings(EMAIL_BACKEND='drawing.mail.UnisenderBackend', UNISENDER_KEY='')
    def test_mailcheck_missing_key(self):
        with self.assertRaisesMessage(CommandError, 'UNISENDER_KEY'):
            call_command('mailcheck', stdout=StringIO())

    @override_settings(EMAIL_BACKEND='drawing.mail.UnisenderBackend', UNISENDER_KEY='secret', UNISENDER_URL='https://go2.unisender.ru/ru/transactional/api/v1/email/send.json', DEFAULT_FROM_EMAIL='no-reply@drawverse.ru')
    def test_mailcheck_reports_domain_and_quota_without_key(self):
        import json
        def response(data):
            result=MagicMock()
            result.__enter__.return_value=result
            result.read.return_value=json.dumps(data).encode()
            return result
        out=StringIO()
        with patch('urllib.request.urlopen', side_effect=[response({'status':'success','accounting':{'emails_included':0,'emails_sent':3}}),response({'status':'success','domains':[{'domain':'drawverse.ru','verification-record':{'status':'confirmed'},'dkim':{'status':'active'}}]})]):
            call_command('mailcheck',stdout=out)
        self.assertIn('confirmed',out.getvalue())
        self.assertNotIn('secret',out.getvalue())

    @staticmethod
    def answer(data):
        import json
        result=MagicMock()
        result.__enter__.return_value=result
        result.read.return_value=json.dumps(data).encode()
        return result

    @override_settings(EMAIL_BACKEND='drawing.mail.ResendBackend', RESEND_API_KEY='')
    def test_mailcheck_missing_resend_key(self):
        with self.assertRaisesMessage(CommandError, 'RESEND_API_KEY'):
            call_command('mailcheck', stdout=StringIO())

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend')
    def test_mailcheck_has_nothing_to_ask_over_smtp(self):
        with self.assertRaises(CommandError):
            call_command('mailcheck', stdout=StringIO())

    @override_settings(EMAIL_BACKEND='drawing.mail.ResendBackend', RESEND_API_KEY='secret',
                       RESEND_URL='https://api.resend.com/emails', DEFAULT_FROM_EMAIL='no-reply@drawverse.ru')
    def test_mailcheck_reports_the_domain_without_showing_the_key(self):
        out=StringIO()
        with patch('urllib.request.urlopen', return_value=self.answer({'data':[{'name':'drawverse.ru','status':'verified'}]})) as call:
            call_command('mailcheck', stdout=out)
        # Список доменов лежит рядом с отправкой, поэтому адрес берётся оттуда же.
        self.assertEqual(call.call_args[0][0].full_url, 'https://api.resend.com/domains')
        self.assertIn('verified', out.getvalue())
        self.assertNotIn('secret', out.getvalue())

    @override_settings(EMAIL_BACKEND='drawing.mail.ResendBackend', RESEND_API_KEY='secret',
                       RESEND_URL='https://api.resend.com/emails', DEFAULT_FROM_EMAIL='no-reply@drawverse.ru')
    def test_mailcheck_says_when_our_own_domain_is_missing(self):
        """Кабинет с чужими доменами выглядит исправным, а письма не уходят."""
        out=StringIO()
        with patch('urllib.request.urlopen', return_value=self.answer({'data':[{'name':'другой.ru','status':'verified'}]})):
            call_command('mailcheck', stdout=out)
        self.assertIn('drawverse.ru', out.getvalue())
        self.assertIn('не уйдут', out.getvalue())

    @override_settings(EMAIL_BACKEND='drawing.mail.ResendBackend', RESEND_API_KEY='secret',
                       RESEND_URL='https://mail.example.com/emails')
    def test_mailcheck_refuses_an_endpoint_that_is_not_resend(self):
        with self.assertRaises(CommandError):
            call_command('mailcheck', stdout=StringIO())

    @override_settings(EMAIL_BACKEND='drawing.mail.ResendBackend', RESEND_API_KEY='secret')
    def test_mailtest_names_the_api_instead_of_a_made_up_smtp_host(self):
        out=StringIO()
        with patch('drawing.management.commands.mailtest.send_mail', return_value=1):
            call_command('mailtest', 'a@example.com', stdout=out)
        self.assertIn('api.resend.com', out.getvalue())
        self.assertNotIn('secret', out.getvalue())

@override_settings(RESEND_API_KEY='test-private-key')
class ResendBackendTests(TestCase):
    def test_account_message_payload_and_acceptance(self):
        import json
        from django.core.mail import EmailMessage
        from .mail import ResendBackend
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"id":"accepted-id"}'
        with patch('urllib.request.urlopen', return_value=response) as request:
            result = ResendBackend().send_messages([
                EmailMessage('Confirmation', 'private link', 'no-reply@drawverse.ru', ['person@example.com'])])
        self.assertEqual(result, 1)
        payload = json.loads(request.call_args.args[0].data)
        self.assertEqual(payload['to'], ['person@example.com'])
        self.assertEqual(payload['text'], 'private link')
        self.assertEqual(payload['from'], 'no-reply@drawverse.ru')

    def test_provider_error_does_not_leak_body(self):
        import urllib.error
        from django.core.mail import EmailMessage
        from .mail import ResendBackend
        error = urllib.error.HTTPError('https://api.resend.com/emails',403,'forbidden',{},None)
        with patch('urllib.request.urlopen', side_effect=error):
            with self.assertRaisesMessage(RuntimeError, 'HTTP 403'):
                ResendBackend().send_messages([EmailMessage('subject','body',to=['a@example.com'])])
            self.assertEqual(ResendBackend(fail_silently=True).send_messages([
                EmailMessage('subject','body',to=['a@example.com'])]),0)

    @override_settings(RESEND_API_KEY='')
    def test_missing_key_fails_before_network(self):
        from django.core.mail import EmailMessage
        from .mail import ResendBackend
        with patch('urllib.request.urlopen') as request:
            with self.assertRaisesMessage(RuntimeError, 'RESEND_API_KEY'):
                ResendBackend().send_messages([EmailMessage('subject','body',to=['a@example.com'])])
        request.assert_not_called()
