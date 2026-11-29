from django.contrib.auth import authenticate, get_user_model
from django.test import TestCase, Client
from django.urls import reverse


class UserModelTests(TestCase):
    """У штатного User не должно быть самодельных полей телефона и адреса."""

    def test_user_has_no_phone_and_address_fields(self):
        field_names = {field.name for field in get_user_model()._meta.get_fields()}

        self.assertNotIn("phone", field_names)
        self.assertNotIn("address", field_names)


class RegistrationTests(TestCase):
    def test_registration_creates_user_and_redirects_to_login(self):
        response = self.client.post(
            reverse("app_user:register"),
            {
                "username": "newuser",
                "password1": "Sup3r-secret",
                "password2": "Sup3r-secret",
                "consent": "on",
            },
        )

        self.assertRedirects(response, reverse("app_user:login"))
        self.assertTrue(get_user_model().objects.filter(username="newuser").exists())

    def test_registration_requires_personal_data_consent(self):
        """Регистрация без согласия на обработку персональных данных не проходит."""
        response = self.client.post(
            reverse("app_user:register"),
            {
                "username": "newuser",
                "password1": "Sup3r-secret",
                "password2": "Sup3r-secret",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username="newuser").exists())
        self.assertContains(response, "Согласие на обработку персональных данных")


class LoginTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="pizza-fan",
            password="Sup3r-secret",
        )

    def test_authenticate_by_username(self):
        self.assertEqual(
            authenticate(username="pizza-fan", password="Sup3r-secret"),
            self.user,
        )

    def test_login_creates_authenticated_session(self):
        response = self.client.post(
            reverse("app_user:login"),
            {"username": "pizza-fan", "password": "Sup3r-secret"},
        )

        self.assertRedirects(response, reverse("app_home:home"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)


class AuthUnifiedLayoutTests(TestCase):
    """Логин и регистрация собираются из единого DOM-каркаса."""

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

    def assert_unified_layout(self, url, template):
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, template)
        self.assertTemplateUsed(response, 'app_home/legal_base.html')
        self.assertTemplateUsed(response, 'app_home/includes/breadcrumbs.html')
        self.assertContains(response, '<link rel="canonical"')

        html = response.content.decode()
        positions = []
        for marker in self.SKELETON:
            self.assertIn(marker, html, f'{url}: отсутствует {marker}')
            positions.append(html.index(marker))
        self.assertEqual(positions, sorted(positions), f'{url}: нарушен порядок DOM-каркаса')

        return response

    def test_login_layout(self):
        response = self.assert_unified_layout(
            reverse('app_user:login'), 'app_user/login.html'
        )

        self.assertContains(response, 'class="legal-block auth-card"')
        self.assertContains(response, 'class="auth-form"')
        self.assertContains(response, 'Войти через Google')
        self.assertContains(response, reverse('app_user:register'))
        self.assertNotContains(response, 'class="auth_container"')

    def test_login_keeps_next_parameter(self):
        response = self.client.get(
            reverse('app_user:login'), {'next': '/order/orders/'}
        )

        self.assertContains(response, '?next=/order/orders/')
        self.assertContains(response, 'name="next" value="/order/orders/"')

    def test_register_layout(self):
        response = self.assert_unified_layout(
            reverse('app_user:register'), 'app_user/register.html'
        )

        self.assertContains(response, 'class="legal-block auth-card"')
        self.assertContains(response, 'class="auth-form"')
        self.assertContains(response, 'class="auth-form__consent"')
        self.assertContains(response, 'Согласие на обработку персональных данных')
        self.assertContains(
            response, f'for="id_consent"'
        )
        self.assertNotContains(response, 'class="auth_container"')
