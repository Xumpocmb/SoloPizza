from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from .models import Review


class BookViewTests(TestCase):
    """Тесты страницы «Книга замечаний и предложений»."""

    def setUp(self):
        self.client = Client()
        self.url = reverse("app_reviews:review_list")
        self.user = User.objects.create_user(username="client1", password="Sup3r-secret")
        self.review = Review.objects.create(
            user=self.user,
            text="Очень вкусная пицца, быстро доставили!",
            rating=5,
            status="approved",
            is_published=True,
        )

    def test_book_view_get(self):
        """GET /reviews/ отдает страницу книги замечаний и предложений."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_reviews/book.html")
        self.assertEqual(list(response.context["comments"]), [self.review])

    def test_book_view_shows_only_approved_and_published(self):
        """В книгу попадают только одобренные и опубликованные отзывы."""
        Review.objects.create(user=self.user, text="Отзыв на модерации", rating=3, status="pending", is_published=True)
        Review.objects.create(user=self.user, text="Отзыв не опубликован", rating=3, status="approved", is_published=False)

        response = self.client.get(self.url)

        self.assertContains(response, "Очень вкусная пицца, быстро доставили!")
        self.assertNotContains(response, "Отзыв на модерации")
        self.assertNotContains(response, "Отзыв не опубликован")

    def test_book_view_empty(self):
        """Если нет замечаний, отображается заглушка."""
        self.review.delete()
        Review.objects.create(user=self.user, text="Отклонённый отзыв", rating=1, status="rejected", is_published=True)

        response = self.client.get(self.url)

        self.assertContains(response, "Пока нет замечаний")
        self.assertContains(response, 'class="review-empty"')

    def test_book_view_uses_review_cards(self):
        """Отзывы выводятся карточками, старая разметка не используется."""
        response = self.client.get(self.url)

        self.assertTemplateUsed(response, "app_home/includes/breadcrumbs.html")
        self.assertContains(response, 'class="reviews-feed"')
        self.assertContains(response, 'class="review-card"')
        self.assertContains(response, 'class="review-card__rating"')
        self.assertContains(response, 'aria-label="Оценка: 5 из 5"')
        self.assertContains(
            response,
            reverse("app_reviews:review_detail", args=[self.review.pk]),
        )
        self.assertNotContains(response, 'class="review-item')

    def test_book_view_marks_own_review_with_status(self):
        """Свой отзыв выделен карточкой и показывает статус модерации."""
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertContains(response, 'class="review-card review-card--own"')
        self.assertContains(response, 'class="review-status review-status--approved"')

    def test_review_detail_hides_reviews_that_are_not_approved(self):
        """Прямая ссылка на неодобренный отзыв недоступна, даже если он помечен опубликованным."""
        pending = Review.objects.create(
            user=self.user, text="Ждёт модерации", rating=3, status="pending", is_published=True
        )

        response = self.client.get(reverse("app_reviews:review_detail", args=[pending.pk]))

        self.assertEqual(response.status_code, 404)


class ReviewsLegalLayoutTests(TestCase):
    """Единый лаконичный каркас публичных страниц отзывов."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="client2", password="Sup3r-secret")
        self.review = Review.objects.create(
            user=self.user,
            text="Проверка дизайна отзывов",
            rating=4,
            status="approved",
            is_published=True,
        )

    def test_review_list_uses_legal_layout(self):
        """GET /reviews/ отдает книгу замечаний в едином каркасе."""
        response = self.client.get(reverse("app_reviews:review_list"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_reviews/book.html")
        self.assertTemplateUsed(response, "app_home/legal_base.html")
        self.assertContains(response, "legal-blocks")
        self.assertContains(response, "Книга замечаний и предложений")
        self.assertContains(response, "Проверка дизайна отзывов")

    def test_review_detail_uses_legal_layout(self):
        """GET /reviews/<id>/ отдает отзыв в единообразном каркасе."""
        response = self.client.get(reverse("app_reviews:review_detail", args=[self.review.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_reviews/review_detail.html")
        self.assertTemplateUsed(response, "app_home/legal_base.html")
        self.assertContains(response, "legal-blocks")
        self.assertContains(response, "Проверка дизайна отзывов")

    def test_add_review_requires_authentication(self):
        """Форма отзыва доступна только авторизованным пользователям."""
        response = self.client.get(reverse("app_reviews:add_review"))

        self.assertEqual(response.status_code, 302)

    def test_review_detail_uses_review_card(self):
        """Страница одного отзыва оформлена той же карточкой."""
        response = self.client.get(
            reverse("app_reviews:review_detail", args=[self.review.pk])
        )

        self.assertTemplateUsed(response, "app_home/includes/breadcrumbs.html")
        self.assertContains(response, 'class="review-card review-card--detail"')
        self.assertContains(response, 'review-card__text--detail')
        self.assertContains(response, 'aria-label="Оценка: 4 из 5"')
        self.assertNotContains(response, 'class="review-item')


class ReviewsCardLayoutTests(TestCase):
    """Публичные страницы отзывов собраны из единого DOM-каркаса."""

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
        self.user = User.objects.create_user(username="client3", password="Sup3r-secret")
        self.review = Review.objects.create(
            user=self.user,
            text="Отзыв для каркаса",
            rating=5,
            status="approved",
            is_published=True,
        )

    def assert_unified_layout(self, url, template):
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, template)
        self.assertTemplateUsed(response, "app_home/legal_base.html")
        self.assertTemplateUsed(response, "app_home/includes/breadcrumbs.html")
        self.assertContains(response, '<link rel="canonical"')

        html = response.content.decode()
        positions = []
        for marker in self.SKELETON:
            self.assertIn(marker, html, f"{url}: отсутствует {marker}")
            positions.append(html.index(marker))
        self.assertEqual(positions, sorted(positions), f"{url}: нарушен порядок DOM-каркаса")

        return response

    def test_book_layout(self):
        response = self.assert_unified_layout(
            reverse("app_reviews:review_list"), "app_reviews/book.html"
        )
        self.assertContains(response, 'class="reviews-header-meta"')
        self.assertContains(response, 'class="legal-block review-cta"')

    def test_review_detail_layout(self):
        response = self.assert_unified_layout(
            reverse("app_reviews:review_detail", args=[self.review.pk]),
            "app_reviews/review_detail.html",
        )
        self.assertContains(response, "Вернуться к списку отзывов")

    def test_add_review_layout_for_authenticated_user(self):
        self.client.force_login(self.user)
        response = self.assert_unified_layout(
            reverse("app_reviews:add_review"), "app_reviews/add_review.html"
        )

        self.assertContains(response, 'class="legal-block review-form-card"')
        self.assertContains(response, 'class="review-notice"')
        self.assertContains(response, 'class="rating-field"')
        self.assertContains(response, 'id="star5"')
        self.assertContains(response, reverse("app_home:privacy"))
        self.assertNotContains(response, 'class="rating-input"')

    def test_add_review_keeps_moderation_logic(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("app_reviews:add_review"),
            {"rating": "5", "text": "Отзыв через обновлённую форму"},
        )

        self.assertRedirects(response, reverse("app_reviews:review_list"))
        review = Review.objects.get(text="Отзыв через обновлённую форму")
        self.assertEqual(review.user, self.user)
        self.assertEqual(review.rating, 5)
        self.assertEqual(review.status, "pending")
        # Публикацию ставит только модератор в админке, не автор отзыва.
        self.assertFalse(review.is_published)


class ReviewAdminModerationTests(TestCase):
    """Модерация отзывов перенесена в админ-панель."""

    def setUp(self):
        self.admin = User.objects.create_superuser(username="moderator", password="Sup3r-secret")
        self.author = User.objects.create_user(username="client4", password="Sup3r-secret")
        self.review = Review.objects.create(
            user=self.author,
            text="Отзыв для модерации в админке",
            rating=5,
            status="pending",
        )
        self.client.force_login(self.admin)

    def test_admin_changelist_is_available(self):
        response = self.client.get(reverse("admin:app_reviews_review_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Отзыв для модерации в админке")

    def test_approve_action_sets_moderator_and_date(self):
        response = self.client.post(
            reverse("admin:app_reviews_review_changelist"),
            {
                "action": "approve_reviews",
                "_selected_action": [str(self.review.pk)],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.review.refresh_from_db()
        self.assertEqual(self.review.status, "approved")
        self.assertEqual(self.review.moderator, self.admin)
        self.assertIsNotNone(self.review.moderation_date)

    def test_reject_action_sets_moderator_and_date(self):
        response = self.client.post(
            reverse("admin:app_reviews_review_changelist"),
            {
                "action": "reject_reviews",
                "_selected_action": [str(self.review.pk)],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.review.refresh_from_db()
        self.assertEqual(self.review.status, "rejected")
        self.assertEqual(self.review.moderator, self.admin)
        self.assertIsNotNone(self.review.moderation_date)

    def test_status_change_in_change_form_sets_moderator_and_date(self):
        response = self.client.post(
            reverse("admin:app_reviews_review_change", args=[self.review.pk]),
            {
                "user": str(self.author.pk),
                "rating": "4",
                "text": "Отредактированный отзыв",
                "status": "approved",
                "is_published": "on",
                "moderation_comment": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.review.refresh_from_db()
        self.assertEqual(self.review.status, "approved")
        self.assertEqual(self.review.rating, 4)
        self.assertEqual(self.review.moderator, self.admin)
        self.assertIsNotNone(self.review.moderation_date)

    def test_old_moderation_pages_are_removed(self):
        self.assertEqual(self.client.get("/reviews/moderation/").status_code, 404)
        self.assertEqual(
            self.client.get(f"/reviews/moderate/{self.review.pk}/").status_code, 404
        )
