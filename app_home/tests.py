import tempfile
from datetime import date, datetime, time
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template import Context, Template
from django.templatetags.static import static
from django.test import TestCase, Client, RequestFactory, override_settings
from django.urls import reverse
from django.contrib.messages import get_messages
from django.utils import timezone

from app_home.context_processors import canonical_context, cookie_consent_context
from app_home.forms import FeedbackForm, VacancyApplicationForm
from app_home.urls import urlpatterns as app_home_patterns
from app_home.models import CafeBranch, CafeBranchPhone, Company, Feedback, Partner, Vacancy, VacancyApplication, InfoPage, SiteSettings, Announcement, WorkingHours
from app_catalog.models import Category, Product, ProductVariant
from app_home.templatetags.static_version import static_v
from app_home.working_hours import (
    get_current_shift,
    is_order_time_allowed,
    order_time_restriction_message,
)


class VacancyApplyViewTests(TestCase):
    """Тесты для представления отклика на вакансию"""
    
    def setUp(self):
        self.client = Client()
        # Создаем тестовую вакансию
        self.vacancy = Vacancy.objects.create(
            title="Тестовая вакансия",
            description="Описание тестовой вакансии",
            is_active=True
        )
        self.url = reverse('app_home:vacancy_apply', args=[self.vacancy.id])
        
    def test_vacancy_apply_view_get(self):
        """Тест GET-запроса к странице отклика на вакансию"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'app_home/vacancy_apply.html')
        self.assertIsInstance(response.context['form'], VacancyApplicationForm)
        self.assertEqual(response.context['vacancy'], self.vacancy)
        
    def test_vacancy_apply_view_post_valid(self):
        """Тест отправки валидной формы отклика"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '375291234567',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата',
            'consent': 'on',
        }
        response = self.client.post(self.url, form_data, follow=True)
        self.assertEqual(response.status_code, 200)
        
        # Проверяем, что запись создана в базе данных
        self.assertEqual(VacancyApplication.objects.count(), 1)
        application = VacancyApplication.objects.first()
        self.assertEqual(application.name, 'Тестовый Кандидат')
        self.assertEqual(application.age, 25)
        self.assertEqual(application.phone, '375291234567')
        self.assertEqual(application.experience_years, 3)
        self.assertEqual(application.work_experience, 'Опыт работы тестового кандидата')
        self.assertEqual(application.vacancy, self.vacancy)
        
        # Проверяем, что отображается сообщение об успехе
        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(len(messages), 1)
        self.assertEqual(str(messages[0]), 'Ваш отклик успешно отправлен! Мы свяжемся с вами в ближайшее время.')
        
    def test_vacancy_apply_view_post_invalid(self):
        """Тест отправки невалидной формы отклика"""
        # Отправляем форму без обязательных полей
        form_data = {
            'name': '',
            'age': '',
            'phone': '',
            'experience_years': '',
            'work_experience': ''
        }
        response = self.client.post(self.url, form_data)
        self.assertEqual(response.status_code, 200)
        
        # Проверяем, что запись не создана в базе данных
        self.assertEqual(VacancyApplication.objects.count(), 0)
        
        # Проверяем, что форма содержит ошибки
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)
        self.assertIn('phone', form.errors)
        
        # Проверяем, что отображается сообщение об ошибке
        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(len(messages), 1)
        self.assertEqual(str(messages[0]), 'Пожалуйста, исправьте ошибки в форме.')
        
    def test_vacancy_apply_view_post_invalid_phone(self):
        """Тест отправки формы с невалидным номером телефона"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '123', # Слишком короткий номер
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата'
        }
        response = self.client.post(self.url, form_data)
        self.assertEqual(response.status_code, 200)
        
        # Проверяем, что запись не создана в базе данных
        self.assertEqual(VacancyApplication.objects.count(), 0)
        
        # Проверяем, что форма содержит ошибки
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)
        
        # Проверяем, что отображается сообщение об ошибке
        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(len(messages), 1)
        self.assertEqual(str(messages[0]), 'Пожалуйста, исправьте ошибки в форме.')
        
    def test_vacancy_apply_nonexistent_vacancy(self):
        """Тест отклика на несуществующую вакансию"""
        url = reverse('app_home:vacancy_apply', args=[999])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)


class FeedbackFormTests(TestCase):
    """Тесты для формы обратной связи"""
    
    def test_valid_phone_number(self):
        """Тест валидного номера телефона"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '375291234567',
            'message': 'Тестовое сообщение',
            'consent': 'on',
        }
        form = FeedbackForm(data=form_data)
        self.assertTrue(form.is_valid())
        
    def test_phone_number_with_plus(self):
        """Тест номера телефона с плюсом"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '+375291234567',
            'message': 'Тестовое сообщение',
            'consent': 'on',
        }
        form = FeedbackForm(data=form_data)
        self.assertTrue(form.is_valid())
        # Проверяем, что плюс был удален
        self.assertEqual(form.cleaned_data['phone'], '375291234567')
        
    def test_phone_number_with_spaces(self):
        """Тест номера телефона с пробелами"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '375 29 123 45 67',
            'message': 'Тестовое сообщение',
            'consent': 'on',
        }
        form = FeedbackForm(data=form_data)
        self.assertTrue(form.is_valid())
        # Проверяем, что пробелы были удалены
        self.assertEqual(form.cleaned_data['phone'], '375291234567')
        
    def test_phone_number_with_dashes(self):
        """Тест номера телефона с дефисами"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '375-29-123-45-67',
            'message': 'Тестовое сообщение',
            'consent': 'on',
        }
        form = FeedbackForm(data=form_data)
        self.assertTrue(form.is_valid())
        # Проверяем, что дефисы были удалены
        self.assertEqual(form.cleaned_data['phone'], '375291234567')
        
    def test_phone_number_with_parentheses(self):
        """Тест номера телефона со скобками"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '+375(29)1234567',
            'message': 'Тестовое сообщение',
            'consent': 'on',
        }
        form = FeedbackForm(data=form_data)
        self.assertTrue(form.is_valid())
        # Проверяем, что скобки и плюс были удалены
        self.assertEqual(form.cleaned_data['phone'], '375291234567')
        
    def test_phone_number_too_short(self):
        """Тест слишком короткого номера телефона"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '12345',
            'message': 'Тестовое сообщение'
        }
        form = FeedbackForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)
        
    def test_phone_number_with_letters(self):
        """Тест номера телефона с буквами, но достаточной длины после удаления букв"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '375abc123456789',
            'message': 'Тестовое сообщение',
            'consent': 'on',
        }
        form = FeedbackForm(data=form_data)
        # Форма должна быть валидной, так как буквы будут удалены, а оставшиеся цифры >= 12
        self.assertTrue(form.is_valid())
        # Проверяем, что буквы были удалены
        self.assertEqual(form.cleaned_data['phone'], '375123456789')
        
    def test_phone_number_with_letters_too_short(self):
        """Тест номера телефона с буквами, который становится слишком коротким после удаления букв"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '375abcdef123',
            'message': 'Тестовое сообщение'
        }
        form = FeedbackForm(data=form_data)
        # Форма не должна быть валидной, так как после удаления букв длина < 12
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)
        
    def test_phone_number_with_special_chars(self):
        """Тест номера телефона со специальными символами, но достаточной длины после их удаления"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '375@#$123456789',
            'message': 'Тестовое сообщение',
            'consent': 'on',
        }
        form = FeedbackForm(data=form_data)
        # Выводим ошибки формы для отладки
        is_valid = form.is_valid()
        if not is_valid:
            print(f"Ошибки формы: {form.errors}")
        # Форма должна быть валидной, так как специальные символы будут удалены, а оставшиеся цифры >= 12
        self.assertTrue(is_valid)
        # Проверяем, что специальные символы были удалены
        self.assertEqual(form.cleaned_data['phone'], '375123456789')
        

class VacancyApplicationFormTests(TestCase):
    """Тесты для формы отклика на вакансию"""
    
    def setUp(self):
        # Создаем тестовую вакансию
        self.vacancy = Vacancy.objects.create(
            title="Тестовая вакансия",
            description="Описание тестовой вакансии",
            is_active=True
        )
    
    def test_valid_phone_number(self):
        """Тест валидного номера телефона"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '375291234567',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата',
            'consent': 'on',
        }
        form = VacancyApplicationForm(data=form_data)
        self.assertTrue(form.is_valid())
        
    def test_phone_number_with_plus(self):
        """Тест номера телефона с плюсом"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '+375291234567',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата',
            'consent': 'on',
        }
        form = VacancyApplicationForm(data=form_data)
        self.assertTrue(form.is_valid())
        # Проверяем, что плюс был удален
        self.assertEqual(form.cleaned_data['phone'], '375291234567')
        
    def test_phone_number_with_spaces(self):
        """Тест номера телефона с пробелами"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '375 29 123 45 67',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата',
            'consent': 'on',
        }
        form = VacancyApplicationForm(data=form_data)
        self.assertTrue(form.is_valid())
        # Проверяем, что пробелы были удалены
        self.assertEqual(form.cleaned_data['phone'], '375291234567')
        
    def test_phone_number_with_dashes(self):
        """Тест номера телефона с дефисами"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '375-29-123-45-67',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата',
            'consent': 'on',
        }
        form = VacancyApplicationForm(data=form_data)
        self.assertTrue(form.is_valid())
        # Проверяем, что дефисы были удалены
        self.assertEqual(form.cleaned_data['phone'], '375291234567')
        
    def test_phone_number_with_parentheses(self):
        """Тест номера телефона со скобками"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '+375(29)1234567',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата',
            'consent': 'on',
        }
        form = VacancyApplicationForm(data=form_data)
        self.assertTrue(form.is_valid())
        # Проверяем, что скобки и плюс были удалены
        self.assertEqual(form.cleaned_data['phone'], '375291234567')
        
    def test_phone_number_too_short(self):
        """Тест слишком короткого номера телефона"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '12345',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата'
        }
        form = VacancyApplicationForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)
        
    def test_phone_number_with_letters(self):
        """Тест номера телефона с буквами, но достаточной длины после удаления букв"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '375abc123456789',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата',
            'consent': 'on',
        }
        form = VacancyApplicationForm(data=form_data)
        # Форма должна быть валидной, так как буквы будут удалены, а оставшиеся цифры >= 12
        self.assertTrue(form.is_valid())
        # Проверяем, что буквы были удалены
        self.assertEqual(form.cleaned_data['phone'], '375123456789')
        
    def test_phone_number_with_letters_too_short(self):
        """Тест номера телефона с буквами, который становится слишком коротким после удаления букв"""
        form_data = {
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '375abcdef123',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата'
        }
        form = VacancyApplicationForm(data=form_data)
        # Форма не должна быть валидной, так как после удаления букв длина < 12
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)
        
    def test_phone_number_with_special_chars(self):
        """Тест номера телефона со специальными символами, но достаточной длины после их удаления"""
        form_data = {
            'vacancy': self.vacancy.id,
            'name': 'Тестовый Кандидат',
            'age': 25,
            'phone': '375@#$123456789',
            'experience_years': 3,
            'work_experience': 'Опыт работы тестового кандидата',
            'consent': 'on',
        }
        form = VacancyApplicationForm(data=form_data)
        # Выводим ошибки формы для отладки
        is_valid = form.is_valid()
        if not is_valid:
            print(f"Ошибки формы: {form.errors}")
        # Форма должна быть валидной, так как специальные символы будут удалены, а оставшиеся цифры >= 12
        self.assertTrue(is_valid)
        # Проверяем, что специальные символы были удалены
        self.assertEqual(form.cleaned_data['phone'], '375123456789')


class FeedbackViewTests(TestCase):
    """Тесты для представления обратной связи"""
    
    def setUp(self):
        self.client = Client()
        self.url = reverse('app_home:feedback')
        
    def test_feedback_view_get(self):
        """Тест GET-запроса к странице обратной связи"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'app_home/feedback.html')
        self.assertIsInstance(response.context['form'], FeedbackForm)
        
    def test_feedback_view_post_valid(self):
        """Тест отправки валидной формы"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '375291234567',
            'message': 'Тестовое сообщение',
            'consent': 'on',
        }
        response = self.client.post(self.url, form_data, follow=True)
        self.assertEqual(response.status_code, 200)
        
        # Проверяем, что запись создана в базе данных
        self.assertEqual(Feedback.objects.count(), 1)
        feedback = Feedback.objects.first()
        self.assertEqual(feedback.name, 'Тестовый Пользователь')
        self.assertEqual(feedback.phone, '375291234567')
        self.assertEqual(feedback.message, 'Тестовое сообщение')
        
        # Проверяем, что отображается сообщение об успехе
        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(len(messages), 1)
        self.assertEqual(str(messages[0]), 'Ваш вопрос/предложение успешно отправлено! Мы свяжемся с вами в ближайшее время.')
        
    def test_feedback_view_post_invalid(self):
        """Тест отправки невалидной формы"""
        # Отправляем форму без обязательных полей
        form_data = {
            'name': '',
            'phone': '',
            'message': ''
        }
        response = self.client.post(self.url, form_data)
        self.assertEqual(response.status_code, 200)
        
        # Проверяем, что запись не создана в базе данных
        self.assertEqual(Feedback.objects.count(), 0)
        
        # Проверяем, что форма содержит ошибки
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)
        self.assertIn('phone', form.errors)
        self.assertIn('message', form.errors)
        
        # Проверяем, что отображается сообщение об ошибке
        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(len(messages), 1)
        self.assertEqual(str(messages[0]), 'Пожалуйста, исправьте ошибки в форме.')
        
    def test_feedback_view_post_invalid_phone(self):
        """Тест отправки формы с невалидным номером телефона"""
        form_data = {
            'name': 'Тестовый Пользователь',
            'phone': '123', # Слишком короткий номер
            'message': 'Тестовое сообщение'
        }
        response = self.client.post(self.url, form_data)
        self.assertEqual(response.status_code, 200)
        
        # Проверяем, что запись не создана в базе данных
        self.assertEqual(Feedback.objects.count(), 0)
        
        # Проверяем, что форма содержит ошибки
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)
        
        # Проверяем, что отображается сообщение об ошибке
        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(len(messages), 1)
        self.assertEqual(str(messages[0]), 'Пожалуйста, исправьте ошибки в форме.')


class OfferViewTests(TestCase):
    """Тесты для публичной оферты"""

    def setUp(self):
        self.client = Client()
        self.url = reverse('app_home:offer')

    def test_offer_view_get(self):
        """Тест GET-запроса к странице публичной оферты"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'app_home/offer.html')
        self.assertEqual(response.context['title'], 'Публичная оферта')
        self.assertContains(response, '1. Предмет оферты')


class PrivacyViewTests(TestCase):
    """Тесты для публичной политики обработки персональных данных"""

    def setUp(self):
        self.client = Client()
        self.url = reverse('app_home:privacy')

    def test_privacy_view_get(self):
        """Тест GET-запроса к странице политики обработки персональных данных"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'app_home/privacy.html')
        self.assertEqual(response.context['title'], 'Политика обработки персональных данных')
        self.assertContains(response, '1. Общие положения')


class CookieConsentContextTests(TestCase):
    """Cookie-баннер: показывается без согласия, скрывается после принятия."""

    def test_cookie_consent_shown_by_default(self):
        request = RequestFactory().get("/")
        request.COOKIES = {}
        self.assertTrue(cookie_consent_context(request)["show_cookie_consent"])

    def test_cookie_consent_hidden_after_accept(self):
        request = RequestFactory().get("/")
        request.COOKIES = {"sp_cookie_consent": "1"}
        self.assertFalse(cookie_consent_context(request)["show_cookie_consent"])


class SeoCanonicalTests(TestCase):
    """Канонические URL и правила для поисковых роботов."""

    def test_canonical_url_ignores_query_string(self):
        request = RequestFactory().get("/catalog/item/picca/?size=1&utm_source=yandex")
        with override_settings(DOMAIN_NAME="https://solo-pizza.by"):
            canonical_url = canonical_context(request)["canonical_url"]

        self.assertEqual(canonical_url, "https://solo-pizza.by/catalog/item/picca/")

    def test_robots_txt_has_clean_param_directives(self):
        response = self.client.get("/robots.txt")

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Clean-param:", content)
        self.assertIn("utm_source", content)
        self.assertIn("size /catalog/item/", content)


class ContactsViewTests(TestCase):
    """Тесты страницы контактов: контакты филиала и реквизиты компании."""

    def setUp(self):
        self.client = Client()
        self.url = reverse('app_home:contacts')
        self.company = Company.objects.create(
            legal_name='ООО «Соло Пицца»',
            short_name='Solo Pizza',
            unpp='291147343',
            address='225409, Республика Беларусь, Брестская область, г. Барановичи, ул. Ленина 9/1',
            bank_name='ОАО «Белинвестбанк»',
            bank_bik='BLBBBY2X',
            account_number='BY28BLBB30120291747343001001',
        )

    def test_contacts_view_get(self):
        """GET /contacts/ отдает страницу с контактами и реквизитами компании."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'app_home/contacts.html')
        self.assertContains(response, 'Реквизиты компании')
        self.assertContains(response, 'ООО «Соло Пицца»')

    def test_contacts_view_contains_feedback_form(self):
        """На странице контактов есть та же форма обратной связи."""
        response = self.client.get(self.url)
        self.assertContains(response, 'legal-form')
        self.assertContains(response, 'name="consent"')
        self.assertContains(response, 'Написать нам')

    def test_contacts_view_shows_all_branches(self):
        """Страница контактов показывает адреса и телефоны всех филиалов."""
        first = CafeBranch.objects.create(name='Ленина', address='ул. Ленина 9/1')
        second = CafeBranch.objects.create(name='Тексер', address='ул. Тексер, 4а')
        CafeBranchPhone.objects.create(branch=first, phone='+375 (29) 5555-84-9')
        CafeBranchPhone.objects.create(branch=first, phone='+375 (44) 5555-84-6')
        CafeBranchPhone.objects.create(branch=second, phone='+375 (29) 5555-268')

        response = self.client.get(self.url)

        self.assertContains(response, 'Ленина')
        self.assertContains(response, 'ул. Ленина 9/1')
        self.assertContains(response, '+375 (29) 5555-84-9')
        self.assertContains(response, '+375 (44) 5555-84-6')
        self.assertContains(response, 'Тексер')
        self.assertContains(response, 'ул. Тексер, 4а')
        self.assertContains(response, '+375 (29) 5555-268')
        self.assertContains(response, 'href="tel:+375295555849"')

    def test_contacts_view_hides_inactive_branches(self):
        """Неактивный филиал не попадает на страницу контактов."""
        CafeBranch.objects.create(name='Скрытый', address='ул. Скрытая, 1', is_active=False)

        response = self.client.get(self.url)

        self.assertNotContains(response, 'Скрытый')

    def test_contacts_view_post_feedback(self):
        """POST на /contacts/ сохраняет обращение и возвращает на контакты."""
        response = self.client.post(
            self.url,
            {
                'name': 'Тестовый Пользователь',
                'phone': '375291234567',
                'message': 'Вопрос со страницы контактов',
                'consent': 'on',
            },
        )

        self.assertRedirects(response, self.url)
        self.assertEqual(Feedback.objects.count(), 1)
        feedback = Feedback.objects.first()
        self.assertEqual(feedback.message, 'Вопрос со страницы контактов')

    def test_contacts_view_post_feedback_invalid(self):
        """Невалидная форма на /contacts/ не создаёт обращение и показывает ошибки."""
        response = self.client.post(self.url, {'name': '', 'phone': '', 'message': ''})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Feedback.objects.count(), 0)
        self.assertFalse(response.context['form'].is_valid())


class PartnersViewTests(TestCase):
    """Тесты страницы партнёров."""

    def setUp(self):
        self.client = Client()
        self.url = reverse('app_home:partners')

    def test_partners_view_get(self):
        """Страница показывает условия скидки и карточку партнёра со ссылкой."""
        Partner.objects.create(name='Кофейня «Ритм»', link='https://example.com/ritm')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'app_home/partners.html')
        self.assertContains(response, 'Скидка 10%')
        self.assertContains(response, 'Кофейня «Ритм»')
        self.assertContains(response, 'href="https://example.com/ritm"')
        self.assertContains(response, 'target="_blank"')
        self.assertContains(response, 'rel="noopener noreferrer"')

    def test_partners_view_without_link(self):
        """Партнёр без ссылки выводится карточкой без перехода."""
        Partner.objects.create(name='Партнёр без сайта')

        response = self.client.get(self.url)

        self.assertContains(response, 'Партнёр без сайта')
        self.assertContains(response, 'Ссылка недоступна')

    def test_partners_view_empty_state(self):
        """При отсутствии партнёров выводится понятное сообщение."""
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'нет активных партнёров')


class InfoPageModelTests(TestCase):
    """Тесты модели контента страницы «Информация»."""

    def test_get_solo_returns_singleton(self):
        """Единая запись контента создаётся один раз и переиспользуется."""
        first = InfoPage.get_solo()
        second = InfoPage.get_solo()

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(InfoPage.objects.count(), 1)

    def test_get_solo_creates_default_record(self):
        """При первом обращении создаётся запись с настройками по умолчанию."""
        InfoPage.objects.all().delete()
        info = InfoPage.get_solo()

        self.assertTrue(InfoPage.objects.filter(pk=info.pk).exists())


class InfoViewTests(TestCase):
    """Тесты страницы информации о компании."""

    def setUp(self):
        self.url = reverse("app_home:info")

    def test_info_view_get(self):
        """GET-запрос к странице информации о компании."""
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_home/info.html")
        self.assertIn("info", response.context)

    def test_info_content_rendered_from_db(self):
        """Текст страницы берётся из модели InfoPage, а не из шаблона."""
        info = InfoPage.objects.create(
            promo_heading="О компании Solo Pizza",
            promo_description="Описание компании из базы",
            philosophy_title="Наша философия",
            philosophy_text="Миссия компании из базы",
            quality_title="Контроль качества",
            quality_text="Текст о качестве из базы",
            quality_training_text="Текст об обучении из базы",
            delivery_title="Доставка",
            delivery_text="Текст о доставке из базы",
            delivery_app_text="Текст об приложении из базы",
            address_title="Наш адрес",
            address_text="Текст об адресе из базы",
            steps_title="Оформление заказа",
            step_1_text="Шаг 1 из базы",
            step_2_text="Шаг 2 из базы",
            step_3_text="Шаг 3 из базы",
            contacts_title="Связаться с нами",
            contacts_text="Текст связи из базы",
            contacts_text_2="Дополнительный текст связи из базы",
        )
        branch = CafeBranch.objects.create(name="Тестовый филиал", address="ул. Тестовая, 1")

        response = self.client.get(self.url)

        self.assertContains(response, "Описание компании из базы")
        self.assertContains(response, "Миссия компании из базы")
        self.assertContains(response, "Текст о качестве из базы")
        self.assertContains(response, "Текст об обучении из базы")
        self.assertContains(response, "Текст о доставке из базы")
        self.assertContains(response, "Текст об приложении из базы")
        self.assertContains(response, "Текст об адресе из базы")
        self.assertContains(response, "Шаг 1 из базы")
        self.assertContains(response, "Шаг 3 из базы")
        self.assertContains(response, "Текст связи из базы")
        self.assertContains(response, "Дополнительный текст связи из базы")


class InfoPagesLayoutTests(TestCase):
    """Единый лаконичный каркас информационных страниц app_home.

    Проверяем не только вёрстку, но и сохранение SEO-разметки: заголовков,
    мета-описаний, canonical и ссылок на контент.
    """

    def setUp(self):
        self.client = Client()
        self.branch = CafeBranch.objects.create(name='Тестовый филиал', address='ул. Тестовая, 1')
        self.vacancy = Vacancy.objects.create(
            title='Тестовая вакансия',
            description='Описание тестовой вакансии',
            is_active=True,
        )

    def assert_legal_page(self, url, template):
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, template)
        self.assertTemplateUsed(response, 'app_home/legal_base.html')
        self.assertContains(response, 'legal-page')
        self.assertContains(response, 'legal-blocks')
        self.assertContains(response, '<link rel="canonical"')
        return response

    def test_delivery_page_uses_legal_layout(self):
        response = self.assert_legal_page(reverse('app_home:delivery'), 'app_home/delivery.html')

        self.assertContains(response, 'Доставка пиццы в Барановичах - Solo Pizza')
        self.assertContains(response, 'Стоимость доставки')
        self.assertContains(response, 'ул. Тестовая, 1')

    def test_discounts_page_uses_legal_layout(self):
        response = self.assert_legal_page(reverse('app_home:discounts'), 'app_home/discounts.html')

        self.assertContains(response, 'Пицца недели')
        self.assertContains(response, 'Выгодные КОМБО')
        self.assertContains(response, 'Скидка на День Рождения')
        self.assertContains(response, 'Скидка на самовывоз')

    def test_info_page_uses_legal_layout(self):
        response = self.assert_legal_page(reverse('app_home:info'), 'app_home/info.html')

        self.assertContains(response, 'О компании Solo Pizza')
        self.assertContains(response, 'Оформление заказа')

    def test_vacancy_list_uses_legal_layout(self):
        response = self.assert_legal_page(reverse('app_home:vacancy_list'), 'app_home/vacancy_list.html')

        self.assertContains(response, 'Тестовая вакансия')
        self.assertContains(response, reverse('app_home:vacancy_detail', args=[self.vacancy.id]))

    def test_vacancy_detail_uses_legal_layout(self):
        url = reverse('app_home:vacancy_detail', args=[self.vacancy.id])
        response = self.assert_legal_page(url, 'app_home/vacancy_detail.html')

        self.assertContains(response, 'Описание тестовой вакансии')
        self.assertContains(response, reverse('app_home:vacancy_apply', args=[self.vacancy.id]))

    def test_vacancy_apply_uses_legal_layout(self):
        url = reverse('app_home:vacancy_apply', args=[self.vacancy.id])
        response = self.assert_legal_page(url, 'app_home/vacancy_apply.html')

        self.assertContains(response, 'name="consent"')
        self.assertContains(response, reverse('app_home:privacy'))


class AppHomeUnifiedLayoutTests(TestCase):
    """Все страницы app_home собираются из одного DOM-каркаса."""

    SKELETON = (
        '<main class="legal-page">',
        '<div class="legal-page__container">',
        '<nav class="legal-breadcrumbs"',
        '<header class="legal-header">',
        '<p class="legal-header__eyebrow">',
        '<h1 class="legal-header__title">',
        '<p class="legal-lead">',
        '<div class="legal-blocks">',
        '<footer class="legal-footer">',
    )

    def setUp(self):
        self.client = Client()
        self.client.force_login(
            User.objects.create_user(username='staff', password='Sup3r-secret', is_staff=True)
        )
        self.branch = CafeBranch.objects.create(name='Тестовый филиал', address='ул. Тестовая, 1')
        self.vacancy = Vacancy.objects.create(
            title='Тестовая вакансия',
            description='Описание тестовой вакансии',
            is_active=True,
        )

    def assert_unified_layout(self, url, template):
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, template)
        self.assertTemplateUsed(response, 'app_home/legal_base.html')
        self.assertContains(response, '<link rel="canonical"')

        html = response.content.decode()
        positions = []
        for marker in self.SKELETON:
            self.assertIn(marker, html, f'{url}: отсутствует {marker}')
            positions.append(html.index(marker))
        self.assertEqual(positions, sorted(positions), f'{url}: нарушен порядок DOM-каркаса')

    def test_home_layout(self):
        self.assert_unified_layout(reverse('app_home:home'), 'app_home/home.html')

    def test_delivery_layout(self):
        self.assert_unified_layout(reverse('app_home:delivery'), 'app_home/delivery.html')

    def test_discounts_layout(self):
        self.assert_unified_layout(reverse('app_home:discounts'), 'app_home/discounts.html')

    def test_info_layout(self):
        self.assert_unified_layout(reverse('app_home:info'), 'app_home/info.html')

    def test_contacts_layout(self):
        self.assert_unified_layout(reverse('app_home:contacts'), 'app_home/contacts.html')

    def test_feedback_layout(self):
        self.assert_unified_layout(reverse('app_home:feedback'), 'app_home/feedback.html')

    def test_partners_layout(self):
        self.assert_unified_layout(reverse('app_home:partners'), 'app_home/partners.html')

    def test_offer_layout(self):
        self.assert_unified_layout(reverse('app_home:offer'), 'app_home/offer.html')

    def test_privacy_layout(self):
        self.assert_unified_layout(reverse('app_home:privacy'), 'app_home/privacy.html')

    def test_account_delete_layout(self):
        self.assert_unified_layout(reverse('app_home:account_delete'), 'app_home/account_delete.html')

    def test_vacancy_list_layout(self):
        self.assert_unified_layout(reverse('app_home:vacancy_list'), 'app_home/vacancy_list.html')

    def test_vacancy_detail_layout(self):
        url = reverse('app_home:vacancy_detail', args=[self.vacancy.id])
        self.assert_unified_layout(url, 'app_home/vacancy_detail.html')

    def test_vacancy_apply_layout(self):
        url = reverse('app_home:vacancy_apply', args=[self.vacancy.id])
        self.assert_unified_layout(url, 'app_home/vacancy_apply.html')

    def test_certificate_sell_layout(self):
        self.assert_unified_layout(reverse('app_home:certificate_sell'), 'app_home/certificates/sell_certificate.html')

    def test_certificate_check_layout(self):
        self.assert_unified_layout(reverse('app_home:certificate_check'), 'app_home/certificates/check_certificate.html')

    def test_404_layout(self):
        response = self.client.get('/page-that-does-not-exist/')

        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, '404.html')
        self.assertTemplateUsed(response, 'app_home/legal_base.html')
        self.assertContains(response, '<link rel="canonical"', status_code=404)

        html = response.content.decode()
        positions = []
        for marker in self.SKELETON:
            self.assertIn(marker, html, f'404: отсутствует {marker}')
            positions.append(html.index(marker))
        self.assertEqual(positions, sorted(positions), '404: нарушен порядок DOM-каркаса')

        self.assertContains(
            response, 'class="legal-block error-page"', status_code=404
        )
        self.assertContains(response, 'Вернуться на главную', status_code=404)
        self.assertNotContains(response, 'class="content-404"', status_code=404)

    def test_forms_share_field_markup_on_errors(self):
        """Ошибки обеих форм обёрнуты в одинаковую DOM-структуру поля."""
        vacancy_url = reverse('app_home:vacancy_apply', args=[self.vacancy.id])

        for url in (reverse('app_home:feedback'), vacancy_url):
            with self.subTest(url=url):
                response = self.client.post(url, {'name': '', 'phone': ''})
                html = response.content.decode()

                self.assertIn('form-group--invalid', html)
                self.assertIn('class="form-error"', html)


class HomeVacancySectionTests(TestCase):
    """Блок вакансий на главной использует общие с остальной главной карточки."""

    def test_vacancies_render_as_home_cards(self):
        Vacancy.objects.create(title='Тестовая вакансия', description='Описание', is_active=True)

        response = self.client.get(reverse('app_home:home'))

        self.assertContains(response, 'class="legal-block home-section" aria-labelledby="home-vacancies-title"')
        self.assertContains(response, 'class="home-product-card home-product-card--vacancy"')
        self.assertContains(response, 'class="home-product-card__desc"')


class HomeRedesignTests(TestCase):
    """Главная собрана из единого DOM-каркаса, слайдшоу отключено как легаси."""

    def setUp(self):
        self.client = Client()
        self.url = reverse('app_home:home')
        Announcement.objects.create(text='Активное объявление', is_active=True)

        branch = CafeBranch.objects.create(name='Тестовый филиал', address='ул. Тестовая, 1', is_active=True)
        category = Category.objects.create(name='Тестовая категория', slug='test-category', is_active=True)
        category.branch.add(branch)
        product = Product.objects.create(
            category=category,
            name='Тестовая пицца',
            slug='test-pizza',
            description='Тестовое описание пиццы',
            is_active=True,
            display_on_main=True,
            is_weekly_special=True,
        )
        ProductVariant.objects.create(product=product, value='25', price=Decimal('12.50'))

    def test_home_uses_unified_layout_and_schema(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'app_home/home.html')
        self.assertTemplateUsed(response, 'app_home/legal_base.html')
        self.assertTemplateUsed(response, 'app_home/includes/breadcrumbs.html')
        self.assertContains(response, '<body class="s-legal s-home-page">')
        self.assertContains(response, 'type="application/ld+json"')
        self.assertContains(response, '<link rel="canonical"')
        self.assertContains(response, 'Пицца в Барановичах с доставкой')
        self.assertContains(response, 'Свежая пицца, горячие блюда')
        self.assertContains(response, 'Активное объявление')

    def test_home_has_no_swiper_assets(self):
        response = self.client.get(self.url)

        self.assertNotContains(response, 'swiper')
        self.assertNotIn('slides', response.context)

    def test_home_sections_are_cards(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'id="home-menu"')
        self.assertContains(response, 'class="home-category-grid"')
        self.assertContains(response, 'Тестовая категория')
        self.assertContains(response, 'class="home-product-grid"')
        self.assertContains(response, 'Тестовая пицца')
        self.assertContains(response, 'Пицца недели')
        self.assertContains(response, 'от 12,50 руб.')
        self.assertContains(response, 'class="home-info-grid"')
        self.assertContains(response, 'Доставка и контакты')
        self.assertContains(response, 'ул. Тестовая, 1')


class AppHomeCoverageTests(TestCase):
    """Автоматически проверяет, что ни одна страница app_home не выпала из каркаса."""

    # Эти URL не рендерят страницу: POST-хендлеры и JSON/редирект сертификатов.
    NON_PAGE_URLS = {'select_branch', 'certificate_use', 'certificate_search'}

    def setUp(self):
        self.client = Client()
        self.client.force_login(
            User.objects.create_user(username='staff', password='Sup3r-secret', is_staff=True)
        )
        self.vacancy = Vacancy.objects.create(
            title='Тестовая вакансия',
            description='Описание тестовой вакансии',
            is_active=True,
        )

    def test_all_page_templates_extend_legal_base(self):
        """Любой новый шаблон страницы app_home обязан наследовать единый каркас."""
        templates_dir = settings.BASE_DIR / 'templates' / 'app_home'
        excluded_names = {'legal_base.html'}

        page_templates = [
            path
            for path in templates_dir.rglob('*.html')
            if path.name not in excluded_names
            and 'includes' not in path.parts
            and not path.name.startswith('_')
        ]
        self.assertTrue(page_templates, 'Не найдено ни одного шаблона страницы app_home')

        for path in page_templates:
            with self.subTest(template=path.relative_to(settings.BASE_DIR)):
                lines = [line.strip() for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
                self.assertEqual(lines[0], "{% extends 'app_home/legal_base.html' %}")

    def test_all_rendered_urls_use_unified_layout(self):
        """Обходит все рендерящие URL приложения и проверяет DOM-каркас."""
        expected = {pattern.name for pattern in app_home_patterns} - self.NON_PAGE_URLS
        checked = set()

        for pattern in app_home_patterns:
            if pattern.name in self.NON_PAGE_URLS:
                continue

            kwargs = {}
            if pattern.name in {'vacancy_detail', 'vacancy_apply'}:
                kwargs['vacancy_id'] = self.vacancy.id

            url = reverse(f'app_home:{pattern.name}', kwargs=kwargs)
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, 'app_home/legal_base.html')

                html = response.content.decode()
                positions = []
                for marker in AppHomeUnifiedLayoutTests.SKELETON:
                    self.assertIn(marker, html, f'{url}: отсутствует {marker}')
                    positions.append(html.index(marker))
                self.assertEqual(positions, sorted(positions), f'{url}: нарушен порядок DOM-каркаса')

            checked.add(pattern.name)

        self.assertEqual(checked, expected, 'Не все страницы app_home проверены')


class SiteSettingsTests(TestCase):
    """Тесты настроек сайта: логотип в шапке и доступность заказов."""

    def setUp(self):
        self.client = Client()
        self.home_url = reverse("app_home:home")

    def test_get_solo_returns_singleton(self):
        first = SiteSettings.get_solo()
        second = SiteSettings.get_solo()

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(SiteSettings.objects.count(), 1)

    def test_header_uses_default_logo_without_upload(self):
        SiteSettings.objects.all().delete()

        response = self.client.get(self.home_url)

        self.assertContains(response, "static/img/sp.png")

    def test_header_uses_uploaded_logo(self):
        image = SimpleUploadedFile(
            "logo.png",
            b"\x89PNG\r\n\x1a\n" + b"0" * 64,
            content_type="image/png",
        )

        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            settings_obj = SiteSettings.get_solo()
            settings_obj.logo = image
            settings_obj.logo_alt = "Логотип Solo Pizza"
            settings_obj.save()

            response = self.client.get(self.home_url)

            self.assertContains(response, settings_obj.logo.url)
            self.assertContains(response, 'alt="Логотип Solo Pizza"')
            self.assertNotContains(response, "static/img/sp.png")

    def test_orders_are_available_by_default(self):
        self.assertTrue(SiteSettings.is_orders_available())

    def test_orders_can_be_disabled_through_site_settings(self):
        settings_obj = SiteSettings.get_solo()
        settings_obj.orders_available = False
        settings_obj.save()

        self.assertFalse(SiteSettings.is_orders_available())

    def test_staff_and_superuser_can_order_when_orders_disabled(self):
        settings_obj = SiteSettings.get_solo()
        settings_obj.orders_available = False
        settings_obj.save()
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)
        superuser = User.objects.create_superuser(username="admin", password="Sup3r-secret")
        regular = User.objects.create_user(username="regular", password="Sup3r-secret")

        self.assertTrue(SiteSettings.is_orders_available(staff))
        self.assertTrue(SiteSettings.is_orders_available(superuser))
        self.assertFalse(SiteSettings.is_orders_available(regular))

    def test_cart_blocks_checkout_when_orders_disabled(self):
        settings_obj = SiteSettings.get_solo()
        settings_obj.orders_available = False
        settings_obj.save()

        response = self.client.get(reverse("app_cart:view_cart"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "В настоящий момент оформление новых заказов недоступно")

    def test_cart_allows_checkout_when_orders_enabled(self):
        SiteSettings.get_solo()

        response = self.client.get(reverse("app_cart:view_cart"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "В настоящий момент оформление новых заказов недоступно")

    def test_cart_does_not_block_staff_when_orders_disabled(self):
        settings_obj = SiteSettings.get_solo()
        settings_obj.orders_available = False
        settings_obj.save()
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)
        self.client.force_login(staff)

        response = self.client.get(reverse("app_cart:view_cart"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "В настоящий момент оформление новых заказов недоступно")

    def test_snow_disabled_by_default(self):
        self.assertFalse(SiteSettings.get_solo().snow_enabled)

    def test_snow_script_absent_when_disabled(self):
        response = self.client.get(self.home_url)

        self.assertNotContains(response, "js/snow.js")

    def test_snow_script_included_when_enabled(self):
        settings_obj = SiteSettings.get_solo()
        settings_obj.snow_enabled = True
        settings_obj.save()

        response = self.client.get(self.home_url)

        self.assertContains(response, "js/snow.js")


class StaticVersionTests(TestCase):
    """Тесты версионирования статики для сброса кеша браузера."""

    def test_static_v_adds_version_from_mtime(self):
        with tempfile.NamedTemporaryFile(suffix=".css") as tmp:
            with mock.patch(
                "app_home.templatetags.static_version.finders.find",
                return_value=tmp.name,
            ):
                rendered = static_v("css/styles.css")

        self.assertTrue(rendered.startswith(static("css/styles.css") + "?v="))
        self.assertRegex(rendered, r"\?v=\d+$")

    def test_static_v_falls_back_when_file_missing(self):
        with mock.patch(
            "app_home.templatetags.static_version.finders.find",
            return_value=None,
        ), override_settings(STATIC_ROOT=None):
            rendered = static_v("css/styles.css")

        self.assertEqual(rendered, static("css/styles.css"))

    def test_base_template_uses_versioned_stylesheet(self):
        response = self.client.get(reverse("app_home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertRegex(
            response.content.decode(),
            r'href="(?:/)?static/css/styles\.css\?v=\d+"',
        )


class AnnouncementTests(TestCase):
    """Блок объявлений на главной странице."""

    def test_home_shows_only_active_announcements(self):
        Announcement.objects.create(text="Активное объявление", is_active=True)
        Announcement.objects.create(text="Скрытое объявление", is_active=False)

        response = self.client.get(reverse("app_home:home"))

        self.assertContains(response, "Активное объявление")
        self.assertNotContains(response, "Скрытое объявление")


class WorkingHoursTests(TestCase):
    """Приём заказов по графику филиала с отсечкой за 30 минут до закрытия."""

    THURSDAY = date(2026, 11, 5)
    FRIDAY = date(2026, 11, 6)

    def setUp(self):
        self.branch = CafeBranch.objects.create(name="Центральный", address="ул. Ленина, 1")
        self.other_branch = CafeBranch.objects.create(name="Северный", address="ул. Мира, 2")

    def add_schedule(self, branch, opening, closing, day_of_week=4, is_closed=False):
        return WorkingHours.objects.create(
            branch=branch,
            day_of_week=day_of_week,
            opening_time=opening,
            closing_time=closing,
            is_closed=is_closed,
        )

    def at(self, day, hour, minute=0):
        return timezone.make_aware(datetime.combine(day, time(hour, minute)))

    def test_orders_stop_thirty_minutes_before_closing(self):
        self.add_schedule(self.branch, time(11), time(23))

        self.assertTrue(is_order_time_allowed(self.branch, at=self.at(self.THURSDAY, 22, 29)))
        self.assertFalse(is_order_time_allowed(self.branch, at=self.at(self.THURSDAY, 22, 30)))
        self.assertFalse(is_order_time_allowed(self.branch, at=self.at(self.THURSDAY, 23, 0)))

    def test_orders_start_at_opening_time(self):
        self.add_schedule(self.branch, time(11), time(23))

        self.assertFalse(is_order_time_allowed(self.branch, at=self.at(self.THURSDAY, 10, 59)))
        self.assertTrue(is_order_time_allowed(self.branch, at=self.at(self.THURSDAY, 11, 0)))

    def test_closed_day_blocks_orders(self):
        self.add_schedule(self.branch, time(11), time(23), is_closed=True)

        self.assertFalse(is_order_time_allowed(self.branch, at=self.at(self.THURSDAY, 12, 0)))

    def test_day_without_schedule_blocks_orders(self):
        self.assertFalse(is_order_time_allowed(self.branch, at=self.at(self.THURSDAY, 12, 0)))

    def test_staff_and_superuser_can_order_at_any_time(self):
        self.add_schedule(self.branch, time(11), time(23), is_closed=True)
        late = self.at(self.THURSDAY, 23, 30)
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)
        superuser = User.objects.create_superuser(username="admin", password="Sup3r-secret")

        self.assertTrue(is_order_time_allowed(self.branch, staff, at=late))
        self.assertTrue(is_order_time_allowed(self.branch, superuser, at=late))

    def test_each_branch_uses_its_own_schedule(self):
        self.add_schedule(self.branch, time(11), time(23))
        self.add_schedule(self.other_branch, time(11), time(20))
        moment = self.at(self.THURSDAY, 20, 30)

        self.assertTrue(is_order_time_allowed(self.branch, at=moment))
        self.assertFalse(is_order_time_allowed(self.other_branch, at=moment))

    def test_overnight_shift_uses_previous_day_schedule(self):
        self.add_schedule(self.branch, time(22), time(2))

        self.assertFalse(is_order_time_allowed(self.branch, at=self.at(self.THURSDAY, 21, 59)))
        self.assertTrue(is_order_time_allowed(self.branch, at=self.at(self.FRIDAY, 1, 29)))
        self.assertFalse(is_order_time_allowed(self.branch, at=self.at(self.FRIDAY, 1, 30)))

    def test_current_shift_is_found_after_midnight(self):
        schedule = self.add_schedule(self.branch, time(22), time(2))

        shift = get_current_shift(self.branch, at=self.at(self.FRIDAY, 1, 0))

        self.assertIsNotNone(shift)
        self.assertEqual(shift.schedule, schedule)
        self.assertEqual(shift.closes_at, self.at(self.FRIDAY, 2, 0))

    def test_restriction_message_explains_cutoff(self):
        self.add_schedule(self.branch, time(11), time(23))

        message = order_time_restriction_message(self.branch, at=self.at(self.THURSDAY, 22, 45))

        self.assertIn("11:00", message)
        self.assertIn("23:00", message)
        self.assertIn("за 30 минут", message)

    def test_working_hours_summary_uniform_week(self):
        """Одинаковый график на все семь дней сводится к одной строке."""
        for day_of_week in range(1, 8):
            self.add_schedule(self.branch, time(11), time(23), day_of_week=day_of_week)

        self.assertEqual(self.branch.working_hours_summary, "Ежедневно 11:00–23:00")

    def test_working_hours_summary_without_schedule(self):
        """Без графика краткое описание не формируется."""
        self.assertIsNone(self.branch.working_hours_summary)

    def test_working_hours_summary_lists_closed_day(self):
        """При неполной неделе график расписывается по дням, включая выходной."""
        for day_of_week in range(1, 7):
            self.add_schedule(self.branch, time(11), time(23), day_of_week=day_of_week)
        self.add_schedule(self.branch, time(11), time(23), day_of_week=7, is_closed=True)

        summary = self.branch.working_hours_summary

        self.assertIn("Понедельник: 11:00–23:00", summary)
        self.assertIn("Воскресенье: выходной", summary)


class OrderAvailabilityTagTests(TestCase):
    """Шаблонный тег учитывает график выбранного филиала и роль пользователя."""

    THURSDAY = date(2026, 11, 5)

    def setUp(self):
        self.branch = CafeBranch.objects.create(name="Центральный", address="ул. Ленина, 1")
        WorkingHours.objects.create(
            branch=self.branch,
            day_of_week=4,
            opening_time=time(11),
            closing_time=time(23),
        )
        self.template = Template(
            "{% load order_availability %}{% are_orders_available as available %}{{ available }}"
        )

    def render_tag(self, at, user=None):
        request = RequestFactory().get("/")
        request.user = user or AnonymousUser()
        with mock.patch("app_home.working_hours._now", return_value=at):
            return self.template.render(Context({"request": request, "selected_branch": self.branch}))

    def at(self, hour, minute=0):
        return timezone.make_aware(datetime.combine(self.THURSDAY, time(hour, minute)))

    def test_tag_allows_checkout_during_working_hours(self):
        self.assertEqual(self.render_tag(self.at(12, 0)), "True")

    def test_tag_disables_checkout_during_last_thirty_minutes(self):
        self.assertEqual(self.render_tag(self.at(22, 45)), "False")

    def test_tag_allows_staff_outside_working_hours(self):
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)

        self.assertEqual(self.render_tag(self.at(23, 30), user=staff), "True")

    def test_tag_allows_staff_when_site_orders_disabled(self):
        settings_obj = SiteSettings.get_solo()
        settings_obj.orders_available = False
        settings_obj.save()
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)

        self.assertEqual(self.render_tag(self.at(12, 0), user=staff), "True")

    def test_tag_blocks_regular_user_when_site_orders_disabled(self):
        settings_obj = SiteSettings.get_solo()
        settings_obj.orders_available = False
        settings_obj.save()
        regular = User.objects.create_user(username="regular", password="Sup3r-secret")

        self.assertEqual(self.render_tag(self.at(12, 0), user=regular), "False")


class AccountDeleteViewTests(TestCase):
    """Страница удаления аккаунта (ссылка для анкеты «Безопасность данных» Google Play)."""

    def setUp(self):
        self.url = reverse("app_home:account_delete")
        self.user = User.objects.create_user(username="del", email="del@example.com", password="x")

    def test_guest_sees_instructions_and_login_link(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Удалить аккаунт")
        self.assertContains(response, reverse("app_user:login"))
        self.assertNotContains(response, 'name="confirm"')

    def test_logged_in_user_sees_form(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get(self.url), 'name="confirm"')

    def test_delete_requires_confirmation(self):
        self.client.force_login(self.user)
        self.client.post(self.url, {})
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_confirmed_delete_removes_user_and_logs_out(self):
        self.client.force_login(self.user)
        response = self.client.post(self.url, {"confirm": "yes"})
        self.assertRedirects(response, reverse("app_home:home"), fetch_redirect_response=False)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_staff_cannot_delete_themselves_here(self):
        self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post(self.url, {"confirm": "yes"})
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_guest_post_deletes_nothing(self):
        response = self.client.post(self.url, {"confirm": "yes"})
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(User.objects.count(), 1)
