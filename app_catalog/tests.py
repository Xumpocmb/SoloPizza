from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from app_catalog.models import Category, Product, ProductVariant
from app_catalog.urls import urlpatterns as catalog_patterns
from app_home.models import CafeBranch


class ProductBranchAvailabilityTests(TestCase):
    """Категория без привязки к филиалам прячет свои товары везде — как is_active=False."""

    def setUp(self):
        self.branch_a = CafeBranch.objects.create(name="Центральный", address="ул. Ленина, 1", check_digit=1)
        self.branch_b = CafeBranch.objects.create(name="Северный", address="ул. Советская, 2", check_digit=2)
        self.linked_category = Category.objects.create(name="Пицца", slug="pizza")
        self.linked_category.branch.add(self.branch_a)
        self.orphan_category = Category.objects.create(name="Роллы", slug="rolls")
        self.product = Product.objects.create(name="Пепперони", slug="pepperoni", category=self.linked_category)
        self.orphan_product = Product.objects.create(name="Филадельфия", slug="philadelphia", category=self.orphan_category)

    def test_product_available_in_linked_branch(self):
        self.assertTrue(self.product.is_available_in_branch(self.branch_a))

    def test_product_unavailable_in_other_branch(self):
        self.assertFalse(self.product.is_available_in_branch(self.branch_b))

    def test_product_of_category_without_branches_is_unavailable_everywhere(self):
        self.assertFalse(self.orphan_product.is_available_in_branch(self.branch_a))
        self.assertFalse(self.orphan_product.is_available_in_branch(self.branch_b))
        self.assertFalse(self.orphan_product.is_available_in_branch(None))

    def test_check_without_branch_passes_linked_categories(self):
        self.assertTrue(self.product.is_available_in_branch(None))


class CatalogCurrencySignTests(TestCase):
    """Знак белорусского рубля выводится после цены, а не перед ней."""

    def setUp(self):
        self.category = Category.objects.create(name="Пицца", slug="pizza")
        self.product = Product.objects.create(
            name="Маргарита",
            slug="margarita",
            category=self.category,
        )
        ProductVariant.objects.create(product=self.product, value="1", price=Decimal("12.50"))

    def test_item_detail_puts_currency_sign_after_price(self):
        response = self.client.get(reverse("app_catalog:item_detail", args=[self.product.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '12,50 <span class="nbrb-icon">BYN</span>')
        self.assertNotContains(response, '<span class="nbrb-icon">BYN</span> 12,50')

    def test_staff_category_page_uses_currency_sign_instead_of_text(self):
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)
        self.client.force_login(staff)

        response = self.client.get(reverse("app_catalog:category_detail", args=[self.category.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_catalog/category_detail_admin.html")
        self.assertContains(response, '12,50 <span class="nbrb-icon">BYN</span>')
        self.assertNotContains(response, "руб.")


class CatalogUnifiedLayoutTests(TestCase):
    """Все страницы каталога собираются из общего DOM-каркаса app_home."""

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
        self.category = Category.objects.create(name="Пицца", slug="pizza")
        self.product = Product.objects.create(
            name="Маргарита",
            slug="margarita",
            category=self.category,
        )
        ProductVariant.objects.create(
            product=self.product,
            value="1",
            price=Decimal("12.50"),
        )

    def assert_unified_layout(self, name, kwargs, template):
        url = reverse(f"app_catalog:{name}", kwargs=kwargs)
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, template)
        self.assertTemplateUsed(response, "app_home/legal_base.html")
        self.assertTemplateUsed(response, "app_home/includes/breadcrumbs.html")
        self.assertContains(response, '<link rel="canonical"')
        self.assertContains(response, "application/ld+json")

        html = response.content.decode()
        positions = []
        for marker in self.SKELETON:
            self.assertIn(marker, html, f"{url}: отсутствует {marker}")
            positions.append(html.index(marker))
        self.assertEqual(positions, sorted(positions), f"{url}: нарушен порядок DOM-каркаса")

        return response

    def test_catalog_page_layout(self):
        self.assert_unified_layout("catalog", {}, "app_catalog/catalog.html")

    def test_category_page_layout(self):
        self.assert_unified_layout(
            "category_detail",
            {"slug": self.category.slug},
            "app_catalog/category_detail.html",
        )

    def test_item_page_layout(self):
        self.assert_unified_layout(
            "item_detail",
            {"slug": self.product.slug},
            "app_catalog/item_detail.html",
        )

    def test_item_page_description_is_under_image_inside_card(self):
        self.product.description = "Соус, сыр, помидоры, орегано."
        self.product.save(update_fields=["description"])

        response = self.client.get(reverse("app_catalog:item_detail", args=[self.product.slug]))
        html = response.content.decode()

        image_start = html.find('<div class="item-image">')
        img_pos = html.find("<img", image_start)
        description_pos = html.find('<p class="item-description">', image_start)
        description_end = html.find("</p>", description_pos)
        info_pos = html.find('<div class="item-info">', image_start)

        self.assertNotEqual(image_start, -1)
        self.assertNotEqual(img_pos, -1)
        self.assertNotEqual(description_pos, -1)
        self.assertNotEqual(info_pos, -1)
        self.assertLess(img_pos, description_pos)
        self.assertLess(description_pos, info_pos)
        self.assertIn(self.product.description, html[description_pos:description_end])

        lead_start = html.find('<p class="legal-lead">')
        lead_end = html.find("</p>", lead_start)
        self.assertNotIn(self.product.description, html[lead_start:lead_end])



class CatalogCoverageTests(TestCase):
    """Автоматически проверяет, что ни одна страница app_catalog не выпала из каркаса."""

    NON_PAGE_URLS = {"get_variant_data", "get_product_variants"}
    # Staff-версия категории остаётся на отдельном служебном макете.
    EXCLUDED_TEMPLATES = {"category_detail_admin.html"}

    def test_all_page_templates_extend_legal_base(self):
        templates_dir = settings.BASE_DIR / "templates" / "app_catalog"
        page_templates = [
            path
            for path in templates_dir.rglob("*.html")
            if "includes" not in path.parts
            and not path.name.startswith("_")
            and path.name not in self.EXCLUDED_TEMPLATES
        ]
        self.assertTrue(page_templates, "Не найдено ни одного шаблона страницы app_catalog")

        for path in sorted(page_templates):
            with self.subTest(template=path.relative_to(settings.BASE_DIR)):
                lines = [
                    line.strip()
                    for line in path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                self.assertEqual(lines[0], "{% extends 'app_home/legal_base.html' %}")

    def test_all_rendered_urls_are_covered(self):
        expected = {pattern.name for pattern in catalog_patterns} - self.NON_PAGE_URLS
        category = Category.objects.create(name="Пицца", slug="pizza")
        product = Product.objects.create(
            name="Маргарита", slug="margarita", category=category
        )

        cases = (
            ("catalog", {}),
            ("category_detail", {"slug": category.slug}),
            ("item_detail", {"slug": product.slug}),
        )
        checked = {name for name, _ in cases}

        self.assertEqual(checked, expected, "Не все страницы app_catalog проверены")
        for name, kwargs in cases:
            with self.subTest(url=name):
                url = reverse(f"app_catalog:{name}", kwargs=kwargs)
                self.assertEqual(self.client.get(url).status_code, 200)
