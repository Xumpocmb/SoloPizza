from django.conf import settings
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from decimal import Decimal
from app_catalog.models import Category, PizzaAddon, PizzaBoard, PizzaSizes, Product, ProductVariant, BoardParams, PizzaSauce, AddonParams
from app_cart.models import CartItem
from app_cart.urls import urlpatterns as cart_patterns
from app_home.models import CafeBranch, Discount
from app_order.models import Order, OrderItem

User = get_user_model()


def create_test_data():
    # Создаем пользователя
    user = User.objects.create_user(username="testuser", password="password")

    # Категории
    category_pizza = Category.objects.create(name="Пицца", slug="pizza")
    category_drink = Category.objects.create(name="Напитки", slug="drinks")

    # Размеры пиццы
    size_large = PizzaSizes.objects.create(name="Большая")
    size_medium = PizzaSizes.objects.create(name="Средняя")

    # Продукты
    product_pizza = Product.objects.create(name="Пепперони", slug="pepperoni", description="Острая пицца", category=category_pizza)

    product_drink = Product.objects.create(name="Кола", slug="cola", description="Газировка", category=category_drink)

    # Варианты товара
    variant_pizza = ProductVariant.objects.create(product=product_pizza, size=size_large, price=500)

    variant_drink = ProductVariant.objects.create(product=product_drink, value="0.5", unit="l", price=80)

    # Борты
    board_cheese = PizzaBoard.objects.create(name="Сырный борт", slug="cheese")
    board_regular = PizzaBoard.objects.create(name="Обычный", slug="regular")

    BoardParams.objects.create(board=board_cheese, size=size_large, price=50)
    BoardParams.objects.create(board=board_regular, size=size_large, price=0)

    # Соусы
    sauce_tomato = PizzaSauce.objects.create(name="Томатный", slug="tomato")

    # Добавки
    addon_olives = PizzaAddon.objects.create(name="Маслины", slug="olives")
    addon_params_olives = AddonParams.objects.create(addon=addon_olives, size=size_large, price=30)

    return {
        "user": user,
        "product_pizza": product_pizza,
        "product_drink": product_drink,
        "variant_pizza": variant_pizza,
        "variant_drink": variant_drink,
        "sauce_tomato": sauce_tomato,
        "board_cheese": board_cheese,
        "board_regular": board_regular,
        "addon_olives": addon_olives,
        "addon_params_olives": addon_params_olives,
    }


class AddToCartViewTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.data = create_test_data()
        self.user = self.data["user"]
        self.client.login(username="testuser", password="password")

    def test_add_pizza_with_options_to_cart(self):
        data = self.data
        pizza = data["product_pizza"]
        variant = data["variant_pizza"]
        sauce = data["sauce_tomato"]
        board_cheese = data["board_cheese"]
        board_regular = data["board_regular"]
        addon_params_olives = data["addon_params_olives"]

        board_params_cheese = BoardParams.objects.get(board=board_cheese, size=variant.size)
        board_params_regular = BoardParams.objects.get(board=board_regular, size=variant.size)

        response = self.client.post(
            reverse("app_cart:add_to_cart", args=[pizza.slug]),
            {
                "variant_id": variant.id,
                "quantity": 2,
                "board1_id": board_params_cheese.id,
                "board2_id": board_params_regular.id,
                "sauce_id": sauce.id,
                "addons": [addon_params_olives.id],
            },
        )

        self.assertEqual(response.status_code, 302)  # Редирект после POST

        cart_item = next(c for c in self.client.session["cart"].values() if c["product_id"] == pizza.id)

        self.assertEqual(cart_item["quantity"], 2)
        self.assertEqual(cart_item["board1_id"], board_params_cheese.id)
        self.assertEqual(cart_item["board2_id"], board_params_regular.id)
        self.assertEqual(cart_item["sauce_id"], sauce.id)
        self.assertEqual(cart_item["addons_ids"], [addon_params_olives.id])

    def test_cannot_add_same_board_twice(self):
        data = self.data
        pizza = data["product_pizza"]
        variant = data["variant_pizza"]
        board_cheese = data["board_cheese"]

        board_params_cheese = BoardParams.objects.get(board=board_cheese, size=variant.size)

        referer = "/catalog/admin-page/"
        response = self.client.post(
            reverse("app_cart:add_to_cart", args=[pizza.slug]),
            {
                "variant_id": variant.id,
                "quantity": 1,
                "board1_id": board_params_cheese.id,
                "board2_id": board_params_cheese.id,
            },
            HTTP_REFERER=referer,
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, referer)
        messages = list(response.wsgi_request._messages)
        self.assertTrue(any("одинаковые борты" in m.message for m in messages))

    def test_adding_same_item_increases_quantity(self):
        data = self.data
        pizza = data["product_pizza"]
        variant = data["variant_pizza"]

        # Первый раз
        self.client.post(reverse("app_cart:add_to_cart", args=[pizza.slug]), {"variant_id": variant.id, "quantity": 1})

        # Второй раз
        self.client.post(reverse("app_cart:add_to_cart", args=[pizza.slug]), {"variant_id": variant.id, "quantity": 2})

        cart = self.client.session["cart"]
        self.assertEqual(len(cart), 1)
        cart_item = next(iter(cart.values()))
        self.assertEqual(cart_item["product_id"], pizza.id)
        self.assertEqual(cart_item["quantity"], 3)

    def test_add_drink_without_options(self):
        data = self.data
        drink = data["product_drink"]
        variant = data["variant_drink"]

        response = self.client.post(reverse("app_cart:add_to_cart", args=[drink.slug]), {"variant_id": variant.id, "quantity": 2})

        self.assertEqual(response.status_code, 302)
        cart_item = next(c for c in self.client.session["cart"].values() if c["product_id"] == drink.id)

        self.assertEqual(cart_item["quantity"], 2)
        self.assertIsNone(cart_item["board1_id"])
        self.assertIsNone(cart_item["board2_id"])
        self.assertIsNone(cart_item["sauce_id"])
        self.assertEqual(cart_item["addons_ids"], [])


class CartTotalsTests(TestCase):
    """Корзина считает полную стоимость: способ получения ещё не выбран."""

    def setUp(self):
        self.size = PizzaSizes.objects.create(name="32")
        self.category = Category.objects.create(name="Пицца", slug="pizza", applies_pizza_discounts=True)
        self.product = Product.objects.create(
            name="Пепперони", slug="pepperoni", category=self.category, is_weekly_special=True
        )
        self.variant = ProductVariant.objects.create(product=self.product, size=self.size, price=Decimal("40.00"))
        self.cart_item = CartItem.objects.create(session_key="s1", item=self.product, item_variant=self.variant, quantity=2)

    def test_weekly_pizza_is_not_discounted(self):
        """Боевая запись акции: название «Акция "Пицца недели"», slug weekly-pizza."""
        Discount.objects.create(name='Акция "Пицца недели"', slug="weekly-pizza", percent=30)

        calculation = self.cart_item.calculate_cart_item_total()

        self.assertEqual(calculation["discount_percent"], Decimal("0"))
        self.assertEqual(calculation["discount_amount"], Decimal("0.00"))
        self.assertFalse(calculation["is_weekly_pizza"])
        self.assertEqual(calculation["original_total"], Decimal("80.00"))
        self.assertEqual(calculation["final_total"], Decimal("80.00"))

    def test_boards_and_addons_are_added_in_full(self):
        board = PizzaBoard.objects.create(name="Сырный борт", slug="cheese")
        board_params = BoardParams.objects.create(board=board, size=self.size, price=Decimal("12.00"))
        addon = PizzaAddon.objects.create(name="Оливки", slug="olives")
        addon_params = AddonParams.objects.create(addon=addon, size=self.size, price=Decimal("3.50"))

        self.cart_item.board1 = board_params
        self.cart_item.save()
        self.cart_item.addons.add(addon_params)

        calculation = self.cart_item.calculate_cart_item_total()

        self.assertEqual(calculation["original_total"], Decimal("111.00"))
        self.assertEqual(calculation["final_total"], Decimal("111.00"))

    def test_discount_appears_only_in_the_order(self):
        """Скидка «Пицца недели» известна только после выбора способа получения."""
        Discount.objects.create(name="Пицца недели", slug="weekly-pizza", percent=30)
        Discount.objects.create(name="Самовывоз", slug="pickup", percent=10)
        branch = CafeBranch.objects.create(name="Центральный", address="ул. Ленина, 1", check_digit=7)
        order = Order.objects.create(
            branch=branch,
            customer_name="Иван",
            phone_number="+375291112233",
            delivery_type="pickup",
            payment_method="cash",
        )
        order_item = OrderItem.objects.create(order=order, product=self.product, variant=self.variant, quantity=2)

        order_calculation = order_item.calculate_item_total()

        self.assertEqual(order_calculation["discount_percent"], Decimal("30"))
        self.assertEqual(order_calculation["final_total"], Decimal("56.00"))
        self.assertEqual(self.cart_item.calculate_cart_item_total()["final_total"], Decimal("80.00"))


class CartUnifiedLayoutTests(TestCase):
    """Страница корзины использует общий DOM-каркас app_home."""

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
            name="Пепперони", slug="pepperoni", category=self.category
        )
        self.variant = ProductVariant.objects.create(
            product=self.product, price=Decimal("12.50")
        )

    def fill_cart(self):
        self.client.post(
            reverse("app_cart:add_to_cart", args=[self.product.slug]),
            {"variant_id": self.variant.id, "quantity": 2},
        )

    def assert_unified_layout(self):
        response = self.client.get(reverse("app_cart:view_cart"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_cart/cart.html")
        self.assertTemplateUsed(response, "app_home/legal_base.html")
        self.assertTemplateUsed(response, "app_home/includes/breadcrumbs.html")
        self.assertContains(response, '<link rel="canonical"', 1)

        html = response.content.decode()
        positions = []
        for marker in self.SKELETON:
            self.assertIn(marker, html, f"отсутствует {marker}")
            positions.append(html.index(marker))
        self.assertEqual(positions, sorted(positions), "нарушен порядок DOM-каркаса")

        return response

    def test_empty_cart_layout(self):
        response = self.assert_unified_layout()
        self.assertContains(response, "Ваша корзина пуста")

    def test_filled_cart_layout(self):
        self.fill_cart()
        response = self.assert_unified_layout()
        self.assertContains(response, 'class="cart-item-card')
        self.assertContains(response, 'class="cart-item-details"')
        self.assertContains(response, 'class="item-info"')
        self.assertContains(response, 'class="item-purchase"')
        self.assertContains(response, 'class="item-option item-option--size"')
        self.assertContains(response, 'class="quantity-form"')
        self.assertContains(response, 'class="remove-form"')
        self.assertContains(response, "Итого к оплате:")

    def test_staff_cart_layout(self):
        staff = User.objects.create_user(
            username="staff", password="Sup3r-secret", is_staff=True
        )
        self.client.force_login(staff)
        self.fill_cart()

        response = self.assert_unified_layout()
        self.assertContains(response, 'id="showAddToOrder"')


class CartCoverageTests(TestCase):
    """Автоматически проверяет, что страница корзины не выпала из каркаса."""

    NON_PAGE_URLS = {"add_to_cart", "update_quantity", "remove_item"}

    def test_all_page_templates_extend_legal_base(self):
        templates_dir = settings.BASE_DIR / "templates" / "app_cart"
        page_templates = [
            path
            for path in templates_dir.rglob("*.html")
            if "includes" not in path.parts and not path.name.startswith("_")
        ]
        self.assertTrue(page_templates, "Не найдено ни одного шаблона страницы app_cart")

        for path in sorted(page_templates):
            with self.subTest(template=path.relative_to(settings.BASE_DIR)):
                lines = [
                    line.strip()
                    for line in path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                self.assertEqual(lines[0], "{% extends 'app_home/legal_base.html' %}")

    def test_all_rendered_urls_are_covered(self):
        expected = {pattern.name for pattern in cart_patterns} - self.NON_PAGE_URLS
        self.assertEqual(expected, {"view_cart"})

        response = self.client.get(reverse("app_cart:view_cart"))
        self.assertEqual(response.status_code, 200)
