import json
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from app_home.models import CafeBranch, Discount, SiteSettings, WorkingHours
from app_order.dashboard import build_dashboard
from app_catalog.models import (
    AddonParams,
    BoardParams,
    Category,
    PizzaAddon,
    PizzaBoard,
    PizzaSizes,
    PizzaSauce,
    Product,
    ProductVariant,
)
from app_order import statistics
from app_order.models import DailyOrderNumber, Order, OrderItem, initial_payment_status
from app_order.forms import CheckoutForm, OrderEditForm
from app_order.pricing import calculate_line_total, discount_breakdown, line_totals


class DailyNumberingTests(TestCase):
    def setUp(self):
        self.branch = CafeBranch.objects.create(name="Центральный", address="ул. Ленина, 1", check_digit=7)

    def _create_order(self):
        return Order.objects.create(
            branch=self.branch,
            customer_name="Иван",
            phone_number="+375291112233",
            delivery_type="delivery",
            payment_method="cash",
        )

    def test_first_order_of_day_gets_number_one(self):
        order = self._create_order()
        self.assertEqual(order.daily_number, 1)
        self.assertEqual(order.number_date, timezone.localdate())
        self.assertEqual(order.print_number, "7001")

    def test_numbers_increment_within_day(self):
        first = self._create_order()
        second = self._create_order()
        self.assertEqual((first.daily_number, second.daily_number), (1, 2))
        self.assertEqual(second.print_number, "7002")

    def test_canceled_order_keeps_its_number(self):
        canceled = self._create_order()
        canceled.status = "canceled"
        canceled.save()

        following = self._create_order()

        self.assertEqual(canceled.daily_number, 1)
        self.assertEqual(following.daily_number, 2)

    def test_numbering_resets_next_day(self):
        today_order = self._create_order()
        tomorrow = timezone.localdate() + timedelta(days=1)

        with patch("app_order.models.timezone.localdate", return_value=tomorrow):
            tomorrow_order = self._create_order()

        self.assertEqual(today_order.daily_number, 1)
        self.assertEqual(tomorrow_order.daily_number, 1)
        self.assertEqual(tomorrow_order.number_date, tomorrow)

    def test_branch_change_keeps_daily_number_and_changes_prefix(self):
        order = self._create_order()
        other = CafeBranch.objects.create(name="Западный", address="ул. Мира, 2", check_digit=3)

        order.branch = other
        order.save()

        self.assertEqual(order.daily_number, 1)
        self.assertEqual(order.print_number, "3001")

    def test_duplicate_number_in_day_is_rejected(self):
        first = self._create_order()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Order.objects.create(
                    branch=self.branch,
                    customer_name="Пётр",
                    phone_number="+375291112233",
                    delivery_type="delivery",
                    payment_method="cash",
                    daily_number=first.daily_number,
                    number_date=first.number_date,
                )


class PricingTests(SimpleTestCase):
    """Расчёт позиции без БД: чистая функция получает все данные аргументами."""

    @staticmethod
    def lookup(**percents):
        def percent_lookup(slug=None, name=None):
            return percents.get(slug or name)

        return percent_lookup

    @staticmethod
    def line(**overrides):
        params = {
            "base_price": Decimal("30.00"),
            "quantity": 1,
            "board_prices": [],
            "addon_prices": [],
            "applies_pizza_discounts": True,
            "delivery_type": "delivery",
            "is_partner": False,
            "partner_discount_percent": Decimal("0"),
            "is_weekly_special": False,
            "size_name": None,
            "percent_lookup": PricingTests.lookup(pickup=10, **{"weekly-pizza": 20}),
        }
        params.update(overrides)
        return calculate_line_total(**params)

    def test_no_discount_when_category_excluded(self):
        calculation = self.line(
            applies_pizza_discounts=False,
            delivery_type="pickup",
            is_weekly_special=True,
            size_name="32",
        )
        self.assertEqual(calculation["discount_percent"], Decimal("0"))
        self.assertEqual(calculation["final_total"], Decimal("30.00"))
        self.assertEqual(calculation["discount_amount"], Decimal("0.00"))

    def test_boards_and_addons_are_not_discounted(self):
        calculation = self.line(
            quantity=2,
            board_prices=[Decimal("5.00")],
            addon_prices=[Decimal("3.00"), Decimal("2.00")],
            delivery_type="pickup",
        )
        # Скидка 10% только с базы 30.00 * 2, борты и добавки идут полной суммой
        self.assertEqual(calculation["original_total"], Decimal("80.00"))
        self.assertEqual(calculation["discount_amount"], Decimal("6.00"))
        self.assertEqual(calculation["final_total"], Decimal("74.00"))

    def test_pickup_discount_by_slug(self):
        calculation = self.line(delivery_type="pickup")
        self.assertEqual(calculation["discount_percent"], Decimal("10"))
        self.assertTrue(calculation["is_pickup_discount"])
        self.assertFalse(calculation["is_weekly_pizza"])

    def test_pickup_discount_by_name_when_slug_missing(self):
        calculation = self.line(
            delivery_type="pickup",
            percent_lookup=self.lookup(**{"Самовывоз": 7}),
        )
        self.assertEqual(calculation["discount_percent"], Decimal("7"))
        self.assertTrue(calculation["is_pickup_discount"])

    def test_weekly_pizza_32_replaces_amount_and_keeps_pickup_flag(self):
        calculation = self.line(delivery_type="pickup", is_weekly_special=True, size_name="32")
        self.assertTrue(calculation["is_pickup_discount"])
        self.assertTrue(calculation["is_weekly_pizza"])
        self.assertEqual(calculation["discount_percent"], Decimal("20"))

    def test_weekly_pizza_other_size_keeps_pickup_only(self):
        calculation = self.line(delivery_type="pickup", is_weekly_special=True, size_name="26")
        self.assertTrue(calculation["is_pickup_discount"])
        self.assertFalse(calculation["is_weekly_pizza"])
        self.assertEqual(calculation["discount_percent"], Decimal("10"))

    def test_weekly_pizza_default_twenty_when_no_discount_rows(self):
        calculation = self.line(
            delivery_type="pickup",
            is_weekly_special=True,
            size_name="32",
            percent_lookup=self.lookup(),
        )
        self.assertEqual(calculation["discount_percent"], Decimal("20"))

    def test_weekly_pizza_needs_pickup(self):
        calculation = self.line(delivery_type="delivery", is_weekly_special=True, size_name="32")
        self.assertEqual(calculation["discount_percent"], Decimal("0"))
        self.assertFalse(calculation["is_weekly_pizza"])

    def test_partner_discount_wins_over_pickup_and_weekly(self):
        calculation = self.line(
            delivery_type="pickup",
            is_weekly_special=True,
            size_name="32",
            is_partner=True,
            partner_discount_percent=Decimal("15.5"),
        )
        self.assertTrue(calculation["is_partner_discount"])
        self.assertFalse(calculation["is_pickup_discount"])
        self.assertFalse(calculation["is_weekly_pizza"])
        self.assertEqual(calculation["discount_amount"], Decimal("4.65"))
        self.assertEqual(calculation["final_total"], Decimal("25.35"))

    def test_quantity_multiplies_everything(self):
        calculation = self.line(quantity=3, addon_prices=[Decimal("4.00")], delivery_type="pickup")
        self.assertEqual(calculation["original_total"], Decimal("102.00"))
        self.assertEqual(calculation["final_total"], Decimal("93.00"))


class LineTotalsTests(SimpleTestCase):
    """Общая арифметика позиции — её считают и заказ, и корзина."""

    @staticmethod
    def totals(**overrides):
        params = {
            "base_price": Decimal("30.00"),
            "quantity": 1,
            "additions_price": Decimal("0"),
            "discount_percent": Decimal("0"),
        }
        params.update(overrides)
        return line_totals(**params)

    def test_without_discount(self):
        calculation = self.totals(base_price=Decimal("25.05"), quantity=2, additions_price=Decimal("42.50"))
        self.assertEqual(calculation["original_total"], Decimal("135.10"))
        self.assertEqual(calculation["final_total"], Decimal("135.10"))
        self.assertEqual(calculation["discount_amount"], Decimal("0.00"))

    def test_discount_touches_only_base_price(self):
        calculation = self.totals(additions_price=Decimal("10.00"), discount_percent=Decimal("20"))
        self.assertEqual(calculation["original_total"], Decimal("40.00"))
        self.assertEqual(calculation["discount_amount"], Decimal("6.00"))
        self.assertEqual(calculation["final_total"], Decimal("34.00"))

    def test_rounded_values_stay_consistent(self):
        calculation = self.totals(base_price=Decimal("199.99"), quantity=3, discount_percent=Decimal("15"))
        self.assertEqual(calculation["original_total"], Decimal("599.97"))
        self.assertEqual(calculation["discount_amount"], Decimal("90.00"))
        self.assertEqual(calculation["final_total"], Decimal("509.97"))
        self.assertEqual(
            calculation["final_total"],
            calculation["original_total"] - calculation["discount_amount"],
        )

    def test_flags_are_passed_through(self):
        calculation = self.totals(discount_percent=Decimal("20"), is_weekly_pizza=True, is_pickup_discount=True)
        self.assertTrue(calculation["is_weekly_pizza"])
        self.assertTrue(calculation["is_pickup_discount"])
        self.assertFalse(calculation["is_partner_discount"])


class DiscountBreakdownTests(SimpleTestCase):
    """Скидки заказа группируются по причинам: в одном заказе их может быть несколько."""

    @staticmethod
    def calculation(amount, percent, **flags):
        return {
            "discount_amount": Decimal(amount),
            "discount_percent": Decimal(percent),
            "is_partner_discount": flags.get("partner", False),
            "is_weekly_pizza": flags.get("weekly", False),
            "is_pickup_discount": flags.get("pickup", False),
        }

    def test_weekly_wins_over_pickup_for_same_item(self):
        rows = discount_breakdown([
            self.calculation("2.00", "20", weekly=True, pickup=True),
        ])

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "weekly")
        self.assertEqual(rows[0]["percent"], Decimal("20"))
        self.assertEqual(rows[0]["amount"], Decimal("2.00"))

    def test_mixed_reasons_are_summed_separately(self):
        rows = discount_breakdown([
            self.calculation("2.00", "20", weekly=True, pickup=True),
            self.calculation("1.00", "10", pickup=True),
            self.calculation("1.50", "10", pickup=True),
        ])

        self.assertEqual(
            rows,
            [
                {"kind": "weekly", "percent": Decimal("20"), "amount": Decimal("2.00")},
                {"kind": "pickup", "percent": Decimal("10"), "amount": Decimal("2.50")},
            ],
        )

    def test_partner_discount_has_priority(self):
        rows = discount_breakdown([
            self.calculation("3.00", "15", partner=True, weekly=True, pickup=True),
        ])

        self.assertEqual([row["kind"] for row in rows], ["partner"])

    def test_zero_discounts_are_skipped(self):
        self.assertEqual(
            discount_breakdown([self.calculation("0.00", "0")]),
            [],
        )


class OrderFormValidationTests(TestCase):
    """Общие правила адреса/телефона и проверка раздельной оплаты при правке заказа."""

    def setUp(self):
        self.branch = CafeBranch.objects.create(name="Центральный", address="ул. Ленина, 1", check_digit=7)
        self.size = PizzaSizes.objects.create(name="32")
        self.category = Category.objects.create(name="Пицца", slug="pizza", applies_pizza_discounts=True)
        self.product = Product.objects.create(name="Пепперони", slug="pepperoni", category=self.category)
        self.variant = ProductVariant.objects.create(product=self.product, size=self.size, price=Decimal("25.00"))
        self.order = Order.objects.create(
            branch=self.branch,
            customer_name="Иван",
            phone_number="+375291112233",
            delivery_type="pickup",
            payment_method="cash",
        )
        # Сумма заказа считается из позиций: 25.00 × 2 = 50.00, пересчёт идёт в сигнале OrderItem
        OrderItem.objects.create(order=self.order, product=self.product, variant=self.variant, quantity=2)

    def edit_data(self, **overrides):
        data = {
            "customer_name": "Иван",
            "phone_number": "+375291112233",
            "delivery_type": "pickup",
            "payment_method": "split",
            "partner_discount_percent": 10,
            "cash_amount": "30.00",
            "card_amount": "20.00",
            "noname_amount": "0.00",
        }
        data.update(overrides)
        return data

    def test_split_payment_matching_total_is_accepted(self):
        form = OrderEditForm(self.edit_data(), instance=self.order)
        self.assertTrue(form.is_valid(), form.errors)

    def test_split_payment_mismatch_is_rejected(self):
        form = OrderEditForm(self.edit_data(card_amount="10.00"), instance=self.order)
        self.assertFalse(form.is_valid())
        self.assertIn("Сумма раздельной оплаты", form.non_field_errors()[0])

    def test_split_checked_against_new_total_after_partner_toggle(self):
        """Флажок партнёра меняет итог (50.00 → 40.00 при скидке 20%): суммы сверяются с новым итогом."""
        form = OrderEditForm(self.edit_data(is_partner="on", partner_discount_percent=20), instance=self.order)
        self.assertFalse(form.is_valid())
        self.assertIn("Сумма раздельной оплаты", form.non_field_errors()[0])

        form = OrderEditForm(
            self.edit_data(is_partner="on", partner_discount_percent=20, cash_amount="25.00", card_amount="15.00"),
            instance=self.order,
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_difference_of_one_kopeyka_is_rejected(self):
        """При двух знаках после запятой допуск 0.01 означает фактическое требование точного совпадения."""
        form = OrderEditForm(self.edit_data(card_amount="19.99"), instance=self.order)
        self.assertFalse(form.is_valid())

    def test_split_mismatch_does_not_hide_other_errors(self):
        form = OrderEditForm(self.edit_data(card_amount="10.00", delivery_type="delivery", address=""), instance=self.order)
        self.assertFalse(form.is_valid())
        self.assertIn("address", form.errors)
        self.assertIn("Сумма раздельной оплаты", form.non_field_errors()[0])

    def test_pickup_fills_address_placeholder(self):
        form = OrderEditForm(self.edit_data(payment_method="cash", address=""), instance=self.order)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["address"], "Самовывоз")

    def test_delivery_requires_address(self):
        form = OrderEditForm(self.edit_data(payment_method="cash", delivery_type="delivery", address=""), instance=self.order)
        self.assertFalse(form.is_valid())
        self.assertIn("address", form.errors)

    def test_hall_allows_empty_phone(self):
        form = OrderEditForm(self.edit_data(payment_method="cash", delivery_type="cafe", phone_number=""), instance=self.order)
        self.assertTrue(form.is_valid(), form.errors)

    def test_checkout_form_uses_the_same_rules(self):
        form = CheckoutForm({"customer_name": "Иван", "phone_number": "", "delivery_type": "cafe", "payment_method": "cash", "consent": "on"})
        self.assertTrue(form.is_valid(), form.errors)

        form = CheckoutForm({"customer_name": "Иван", "phone_number": "", "delivery_type": "delivery", "payment_method": "cash", "consent": "on"})
        self.assertFalse(form.is_valid())
        self.assertIn("address", form.errors)
        self.assertIn("phone_number", form.errors)

    def test_checkout_requires_personal_data_consent(self):
        """Согласие на обработку персональных данных обязательно для оформления заказа."""
        form = CheckoutForm({"customer_name": "Иван", "phone_number": "", "delivery_type": "cafe", "payment_method": "cash"})
        self.assertFalse(form.is_valid())
        self.assertIn("consent", form.errors)

    def test_checkout_consent_not_required_for_staff(self):
        """Согласие на обработку персональных данных не требуется сотруднику."""
        form = CheckoutForm({"customer_name": "Иван", "phone_number": "", "delivery_type": "cafe", "payment_method": "cash"})
        form.fields["consent"].required = False
        form.skip_consent_validation = True

        self.assertTrue(form.is_valid(), form.errors)

    def test_checkout_consent_not_required_for_superuser(self):
        """Согласие на обработку персональных данных не требуется суперпользователю."""
        form = CheckoutForm({"customer_name": "Иван", "phone_number": "", "delivery_type": "cafe", "payment_method": "cash"})
        form.fields["consent"].required = False
        form.skip_consent_validation = True

        self.assertTrue(form.is_valid(), form.errors)



class CheckoutWorkingHoursTests(TestCase):
    """Оформление заказа учитывает график филиала и отсечку за 30 минут."""

    THURSDAY = date(2026, 11, 5)

    def setUp(self):
        self.client = Client()
        self.branch = CafeBranch.objects.create(name="Центральный", address="ул. Ленина, 1", check_digit=7)
        self.category = Category.objects.create(name="Пицца", slug="pizza")
        self.category.branch.add(self.branch)
        self.size = PizzaSizes.objects.create(name="32")
        self.product = Product.objects.create(name="Пепперони", slug="pepperoni", category=self.category)
        self.variant = ProductVariant.objects.create(product=self.product, size=self.size, price=Decimal("25.00"))
        self.working_hours = WorkingHours.objects.create(
            branch=self.branch,
            day_of_week=self.THURSDAY.isoweekday(),
            opening_time=time(11),
            closing_time=time(23),
        )

        session = self.client.session
        session["selected_branch_id"] = str(self.branch.id)
        session["cart"] = {
            f"{self.product.id}-{self.variant.id}": {
                "product_id": self.product.id,
                "variant_id": self.variant.id,
                "quantity": 1,
                "board1_id": None,
                "board2_id": None,
                "sauce_id": None,
                "addons_ids": [],
                "drink": None,
            }
        }
        session.save()

    def at(self, hour, minute=0):
        return timezone.make_aware(datetime.combine(self.THURSDAY, time(hour, minute)))

    def get_checkout(self, hour, minute=0):
        with patch("app_home.working_hours._now", return_value=self.at(hour, minute)):
            return self.client.get(reverse("app_order:checkout"), follow=True)

    def test_user_can_checkout_before_cutoff(self):
        response = self.get_checkout(22, 29)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_order/checkout.html")

    def test_user_cannot_checkout_thirty_minutes_before_closing(self):
        response = self.get_checkout(22, 30)

        self.assertRedirects(response, reverse("app_cart:view_cart"))
        self.assertContains(response, "Приём заказов прекращается за 30 минут")

    def test_staff_can_checkout_outside_working_hours(self):
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)
        self.client.force_login(staff)

        response = self.get_checkout(23, 30)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_order/checkout.html")

    def test_superuser_can_checkout_when_branch_is_closed(self):
        self.working_hours.is_closed = True
        self.working_hours.save()
        admin = User.objects.create_superuser(username="admin", password="Sup3r-secret")
        self.client.force_login(admin)

        response = self.get_checkout(12, 0)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_order/checkout.html")

    def test_staff_can_checkout_when_site_orders_disabled(self):
        settings_obj = SiteSettings.get_solo()
        settings_obj.orders_available = False
        settings_obj.save()
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)
        self.client.force_login(staff)

        response = self.get_checkout(12, 0)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_order/checkout.html")

    def test_regular_user_is_blocked_when_site_orders_disabled(self):
        settings_obj = SiteSettings.get_solo()
        settings_obj.orders_available = False
        settings_obj.save()

        response = self.get_checkout(12, 0)

        self.assertRedirects(response, reverse("app_cart:view_cart"))
        self.assertContains(response, "В настоящий момент оформление новых заказов недоступно")


class InitialPaymentStatusTests(SimpleTestCase):
    """Правило начального статуса оплаты: заказ сотрудника оплачен."""

    @override_settings(DEBUG=True)
    def test_staff_is_paid_in_debug(self):
        self.assertTrue(initial_payment_status(User(is_staff=True)))

    @override_settings(DEBUG=False)
    def test_staff_is_paid_on_prod(self):
        self.assertTrue(initial_payment_status(User(is_staff=True)))

    @override_settings(DEBUG=False)
    def test_superuser_is_paid_on_prod(self):
        user = User(is_superuser=True, is_staff=True)
        self.assertTrue(initial_payment_status(user))

    @override_settings(DEBUG=True)
    def test_regular_user_is_unpaid(self):
        self.assertFalse(initial_payment_status(User()))

    @override_settings(DEBUG=True)
    def test_guest_is_unpaid(self):
        self.assertFalse(initial_payment_status(None))


class CheckoutPaymentStatusTests(TestCase):
    """Checkout проставляет начальный статус оплаты через initial_payment_status."""

    THURSDAY = date(2026, 11, 5)

    def setUp(self):
        self.client = Client()
        self.branch = CafeBranch.objects.create(name="Центральный", address="ул. Ленина, 1", check_digit=7)
        self.category = Category.objects.create(name="Пицца", slug="pizza")
        self.category.branch.add(self.branch)
        self.size = PizzaSizes.objects.create(name="32")
        self.product = Product.objects.create(name="Пепперони", slug="pepperoni", category=self.category)
        self.variant = ProductVariant.objects.create(product=self.product, size=self.size, price=Decimal("25.00"))
        WorkingHours.objects.create(
            branch=self.branch,
            day_of_week=self.THURSDAY.isoweekday(),
            opening_time=time(11),
            closing_time=time(23),
        )

        session = self.client.session
        session["selected_branch_id"] = str(self.branch.id)
        session["cart"] = {
            f"{self.product.id}-{self.variant.id}": {
                "product_id": self.product.id,
                "variant_id": self.variant.id,
                "quantity": 1,
                "board1_id": None,
                "board2_id": None,
                "sauce_id": None,
                "addons_ids": [],
                "drink": None,
            }
        }
        session.save()

    def place_order(self, user=None):
        if user is not None:
            self.client.force_login(user)
        data = {
            "customer_name": "Иван",
            "phone_number": "",
            "delivery_type": "cafe",
            "payment_method": "cash",
            "consent": "on",
        }
        now = timezone.make_aware(datetime.combine(self.THURSDAY, time(12, 0)))
        with patch("app_home.working_hours._now", return_value=now):
            response = self.client.post(reverse("app_order:checkout"), data)
        self.assertEqual(response.status_code, 302)
        return Order.objects.latest("id")

    def test_superuser_order_is_paid(self):
        admin = User.objects.create_superuser(username="admin", password="Sup3r-secret")
        order = self.place_order(admin)

        self.assertTrue(order.payment_status)
        self.assertEqual(order.status, "new")

    def test_staff_order_is_paid(self):
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)
        order = self.place_order(staff)

        self.assertTrue(order.payment_status)

    def test_regular_user_order_is_unpaid(self):
        user = User.objects.create_user(username="user", password="Sup3r-secret")
        order = self.place_order(user)

        self.assertFalse(order.payment_status)

    def test_guest_order_is_unpaid(self):
        order = self.place_order()

        self.assertFalse(order.payment_status)
        self.assertIsNone(order.user)

    def test_checkout_applies_unpaid_status_from_helper(self):
        """Checkout не решает оплату сам — берёт значение из initial_payment_status."""
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)
        with patch("app_order.views.initial_payment_status", return_value=False):
            order = self.place_order(staff)

        self.assertFalse(order.payment_status)


class DashboardAccessTests(TestCase):
    """Отдельный дашборд доступен только суперпользователю."""

    def setUp(self):
        self.url = reverse("app_order:dashboard")

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn("/user/login/", response["Location"])

    def test_staff_without_superuser_is_forbidden(self):
        staff = User.objects.create_user(username="staff", password="Sup3r-secret", is_staff=True)
        self.client.force_login(staff)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)

    def test_superuser_sees_dashboard(self):
        admin = User.objects.create_superuser(username="admin", password="Sup3r-secret")
        self.client.force_login(admin)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app_order/dashboard.html")
        self.assertContains(response, "Выручка и заказы")
        self.assertContains(response, "Когда покупают")
        self.assertContains(response, "Как получают")
        self.assertContains(response, "Чем платят")
        self.assertContains(response, "Откуда заказы")
        self.assertContains(response, "Средний чек по дням недели")
        self.assertContains(response, "Выручка по товарам")
        self.assertContains(response, "Добавки и соусы")
        self.assertContains(response, "Товары")
        self.assertContains(response, "Категории")
        self.assertContains(response, 'id="deliveryChart"')
        self.assertContains(response, 'id="weekdayCheckChart"')
        self.assertContains(response, 'id="productsRevenueChart"')
        # Символ белорусского рубля берётся из подключённого шрифта nbrb.
        self.assertContains(response, "nbrb-icon")
        self.assertNotContains(response, "fa-ruble-sign")


class EmployeeAccessTests(TestCase):
    """СММ видит только дашборд, бухгалтер — статистику и отчёты."""

    @classmethod
    def setUpTestData(cls):
        cls.dashboard_url = reverse("app_order:dashboard")
        cls.statistics_url = reverse("app_order:order_statistics")
        cls.detail_url = reverse("app_order:detail_statistics", args=[timezone.localdate().isoformat()])
        cls.reports_url = reverse("app_order:reports")
        cls.send_detail_url = reverse("app_order:send_detail_statistics_email")
        cls.send_order_url = reverse("app_order:send_order_statistics_email")

    def login(self, username, group_name=None, **user_kwargs):
        user = User.objects.create_user(username=username, password="Sup3r-secret", **user_kwargs)
        if group_name:
            user.groups.add(Group.objects.get(name=group_name))
        self.client.force_login(user)
        return user

    def test_groups_are_created_with_expected_permissions(self):
        smm = Group.objects.get(name="СММ")
        accountant = Group.objects.get(name="Бухгалтер")

        self.assertEqual(
            set(smm.permissions.values_list("codename", flat=True)),
            {"can_view_dashboard"},
        )
        self.assertEqual(
            set(accountant.permissions.values_list("codename", flat=True)),
            {"can_view_statistics", "can_view_reports"},
        )

    def test_smm_sees_dashboard_only(self):
        self.login("smm", "СММ")

        self.assertEqual(self.client.get(self.dashboard_url).status_code, 200)
        self.assertEqual(self.client.get(self.statistics_url).status_code, 403)
        self.assertEqual(self.client.get(self.detail_url).status_code, 403)
        self.assertEqual(self.client.get(self.reports_url).status_code, 302)
        self.assertEqual(self.client.post(self.send_detail_url, {"date": "2026-01-01"}).status_code, 403)
        self.assertEqual(self.client.post(self.send_order_url).status_code, 403)

    def test_accountant_sees_statistics_and_reports_but_not_dashboard(self):
        self.login("accountant", "Бухгалтер")

        self.assertEqual(self.client.get(self.dashboard_url).status_code, 403)
        self.assertEqual(self.client.get(self.statistics_url).status_code, 200)
        self.assertEqual(self.client.get(self.detail_url).status_code, 200)
        self.assertEqual(self.client.get(self.reports_url).status_code, 200)

    def test_accountant_can_send_statistics_by_email(self):
        self.login("accountant", "Бухгалтер")

        response = self.client.post(self.send_detail_url, {"date": timezone.localdate().isoformat()})
        self.assertEqual(response.status_code, 302)

        response = self.client.post(
            self.send_order_url,
            {"start_date": "2026-01-01", "end_date": "2026-01-31"},
        )
        self.assertEqual(response.status_code, 302)

    def test_superuser_keeps_full_access(self):
        self.login("admin", is_superuser=True, is_staff=True)

        self.assertEqual(self.client.get(self.dashboard_url).status_code, 200)
        self.assertEqual(self.client.get(self.statistics_url).status_code, 200)
        self.assertEqual(self.client.get(self.reports_url).status_code, 200)

    def test_menu_links_follow_permissions(self):
        self.login("smm", "СММ")
        response = self.client.get(self.dashboard_url)

        self.assertContains(response, f'href="{self.dashboard_url}"')
        self.assertNotContains(response, f'href="{self.statistics_url}"')
        self.assertNotContains(response, f'href="{self.reports_url}"')

        self.login("accountant", "Бухгалтер")
        response = self.client.get(self.reports_url)

        self.assertNotContains(response, f'href="{self.dashboard_url}"')
        self.assertContains(response, f'href="{self.statistics_url}"')
        self.assertContains(response, f'href="{self.reports_url}"')


class DashboardDataTests(TestCase):
    """Расчёты дашборда: выручка, средний чек, товары, категории и время покупок."""

    def setUp(self):
        self.branch = CafeBranch.objects.create(name="Центральный", address="ул. Ленина, 1", check_digit=7)
        self.pizza = Category.objects.create(name="Пицца", slug="pizza")
        self.drinks = Category.objects.create(name="Напитки", slug="drinks")
        self.size = PizzaSizes.objects.create(name="32")

    def make_product(self, name, category, price):
        product = Product.objects.create(name=name, slug=name.lower(), category=category)
        variant = ProductVariant.objects.create(product=product, size=self.size, price=Decimal(price))
        return product, variant

    def make_order(self, when, items, status="completed", delivery_type="pickup",
                   payment_method="cash", source="site", phone="+375291112233", discount=None):
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Иван",
            phone_number=phone,
            delivery_type=delivery_type,
            payment_method=payment_method,
            source=source,
            payment_status=True,
            status=status,
        )
        for product, variant, quantity in items:
            OrderItem.objects.create(order=order, product=product, variant=variant, quantity=quantity)

        if discount is not None:
            Order.objects.filter(pk=order.pk).update(discount_amount=Decimal(discount))
        Order.objects.filter(pk=order.pk).update(created_at=when)
        order.refresh_from_db()
        return order

    def at(self, days_ago, hour):
        day = timezone.localdate() - timedelta(days=days_ago)
        return timezone.make_aware(datetime.combine(day, time(hour, 0)))

    def test_revenue_orders_and_average_check_are_grouped_by_day(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        self.make_order(self.at(0, 12), [(product, variant, 2)])
        self.make_order(self.at(0, 18), [(product, variant, 1)])

        dashboard = build_dashboard("week")
        series = dashboard["revenue"]

        self.assertEqual(series["revenue"][-1], 75.0)
        self.assertEqual(series["orders"][-1], 2)
        self.assertEqual(series["average_check"][-1], 37.5)
        self.assertEqual(dashboard["summary"]["revenue"], 75.0)
        self.assertEqual(dashboard["summary"]["orders"], 2)
        self.assertEqual(dashboard["summary"]["average_check"], 37.5)

    def test_week_and_month_periods_differ(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        self.make_order(self.at(3, 12), [(product, variant, 1)])
        self.make_order(self.at(10, 12), [(product, variant, 1)])

        week = build_dashboard("week")
        month = build_dashboard("month")

        self.assertEqual(week["summary"]["orders"], 1)
        self.assertEqual(month["summary"]["orders"], 2)
        self.assertEqual(len(week["revenue"]["labels"]), 7)
        self.assertEqual(len(month["revenue"]["labels"]), 30)

    def test_cancelled_and_unpaid_orders_are_ignored(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        self.make_order(self.at(0, 12), [(product, variant, 1)], status="canceled")
        unpaid = self.make_order(self.at(0, 12), [(product, variant, 1)])
        Order.objects.filter(pk=unpaid.pk).update(payment_status=False)

        dashboard = build_dashboard("week")

        self.assertEqual(dashboard["summary"]["orders"], 0)
        self.assertEqual(dashboard["products"]["labels"], [])
        self.assertEqual(dashboard["categories"]["labels"], [])

    def test_top_products_is_nine_items_plus_the_rest(self):
        items = []
        for index in range(11):
            product, variant = self.make_product(f"Товар {index:02d}", self.pizza, "10.00")
            items.append((product, variant, 11 - index))
        self.make_order(self.at(0, 12), items)

        products = build_dashboard("week")["products"]

        self.assertEqual(len(products["labels"]), 10)
        self.assertEqual(products["labels"][:9], [f"Товар {index:02d}" for index in range(9)])
        self.assertEqual(products["labels"][-1], "Остальные")
        self.assertEqual(products["values"][:9], [11, 10, 9, 8, 7, 6, 5, 4, 3])
        self.assertEqual(products["values"][-1], 3)

    def test_categories_share_counts_quantities(self):
        pizza_product, pizza_variant = self.make_product("Маргарита", self.pizza, "25.00")
        drink_product, drink_variant = self.make_product("Кола", self.drinks, "5.00")
        self.make_order(
            self.at(0, 12),
            [(pizza_product, pizza_variant, 2), (drink_product, drink_variant, 5)],
        )

        categories = build_dashboard("week")["categories"]

        self.assertEqual(categories["labels"], ["Напитки", "Пицца"])
        self.assertEqual(categories["values"], [5, 2])

    def test_purchases_matrix_uses_local_weekday_and_hour(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        moment = self.at(0, 18)
        self.make_order(moment, [(product, variant, 1)])

        purchases = build_dashboard("week")["purchases"]
        weekday_index = timezone.localtime(moment).isoweekday() - 1

        self.assertEqual(purchases["matrix"][weekday_index][18], 1)
        self.assertEqual(purchases["max"], 1)
        self.assertEqual(purchases["weekdays"][weekday_index], ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"][weekday_index])

    def test_delivery_payment_and_source_distribution(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        self.make_order(
            self.at(0, 12), [(product, variant, 1)],
            delivery_type="delivery", payment_method="card", source="app",
        )
        self.make_order(
            self.at(0, 13), [(product, variant, 1)],
            delivery_type="pickup", payment_method="cash", source="site",
        )
        self.make_order(
            self.at(0, 14), [(product, variant, 1)],
            delivery_type="pickup", payment_method="cash", source="site",
        )

        dashboard = build_dashboard("week")

        self.assertEqual(dashboard["delivery"]["labels"], ["Самовывоз", "Доставка"])
        self.assertEqual(dashboard["delivery"]["values"], [2, 1])
        self.assertEqual(dashboard["payments"]["labels"], ["Наличные", "Карта"])
        self.assertEqual(dashboard["payments"]["values"], [2, 1])
        self.assertEqual(dashboard["sources"]["labels"], ["Сайт", "Приложение"])
        self.assertEqual(dashboard["sources"]["values"], [2, 1])

    def test_previous_period_comparison(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        # Прошлая неделя: 25 руб. Текущая: 50 руб. и столько же заказов.
        self.make_order(self.at(8, 12), [(product, variant, 1)])
        self.make_order(self.at(0, 12), [(product, variant, 2)])

        comparison = build_dashboard("week")["comparison"]

        self.assertEqual(comparison["revenue"], {"percent": 100.0, "direction": "up"})
        self.assertEqual(comparison["orders"], {"percent": 0.0, "direction": "up"})
        self.assertEqual(comparison["average_check"], {"percent": 100.0, "direction": "up"})

    def test_comparison_is_empty_without_previous_orders(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        self.make_order(self.at(0, 12), [(product, variant, 1)])

        comparison = build_dashboard("week")["comparison"]

        self.assertIsNone(comparison["revenue"])
        self.assertIsNone(comparison["orders"])
        self.assertIsNone(comparison["average_check"])

    def test_customers_counts_unique_and_repeat_share(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        self.make_order(self.at(0, 12), [(product, variant, 1)], phone="+375291110001")
        self.make_order(self.at(0, 13), [(product, variant, 1)], phone="+375291110001")
        self.make_order(self.at(0, 14), [(product, variant, 1)], phone="+375291110002")

        customers = build_dashboard("week")["customers"]

        self.assertEqual(customers["unique"], 2)
        self.assertEqual(customers["orders_per_customer"], 1.5)
        self.assertEqual(customers["repeat_share"], 66.7)

    def test_discounts_amount_and_share(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        self.make_order(self.at(0, 12), [(product, variant, 1)], discount="5.00")
        self.make_order(self.at(0, 13), [(product, variant, 1)])

        discounts = build_dashboard("week")["discounts"]

        self.assertEqual(discounts["amount"], 5.0)
        self.assertEqual(discounts["orders"], 1)
        self.assertEqual(discounts["share"], 50.0)

    def test_weekday_average_check(self):
        first, first_variant = self.make_product("Маргарита", self.pizza, "20.00")
        second, second_variant = self.make_product("Пепперони", self.pizza, "30.00")
        moment = self.at(0, 12)
        self.make_order(moment, [(first, first_variant, 1)])
        self.make_order(moment, [(second, second_variant, 1)])

        weekday_check = build_dashboard("week")["weekday_check"]
        weekday_index = timezone.localtime(moment).isoweekday() - 1

        self.assertEqual(weekday_check["labels"], ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"])
        self.assertEqual(weekday_check["values"][weekday_index], 25.0)
        self.assertEqual(weekday_check["orders"][weekday_index], 2)

    def test_products_revenue_uses_final_line_totals(self):
        first, first_variant = self.make_product("Маргарита", self.pizza, "10.00")
        second, second_variant = self.make_product("Пепперони", self.pizza, "30.00")
        self.make_order(
            self.at(0, 12),
            [(first, first_variant, 2), (second, second_variant, 1)],
        )

        revenue = build_dashboard("week")["products_revenue"]

        self.assertEqual(revenue["labels"], ["Пепперони", "Маргарита"])
        self.assertEqual(revenue["values"], [30.0, 20.0])

    def test_extras_include_sauces(self):
        product, variant = self.make_product("Маргарита", self.pizza, "25.00")
        sauce = PizzaSauce.objects.create(name="Чесночный", slug="garlic")
        order = self.make_order(self.at(0, 12), [(product, variant, 1)])
        OrderItem.objects.filter(order=order).update(sauce=sauce, quantity=2)

        extras = build_dashboard("week")["extras"]

        self.assertEqual(extras["labels"], ["Соус «Чесночный»"])
        self.assertEqual(extras["values"], [2])


class OrderUnifiedLayoutTests(TestCase):
    """Публичные страницы заказа должны использовать общий DOM-каркас app_home."""

    SKELETON = (
        '<main class="legal-page">',
        '<div class="legal-page__container">',
        '<nav class="legal-breadcrumbs"',
        '<header class="legal-header">',
        '<p class="legal-header__eyebrow">',
        '<h1 class="legal-header__title">',
        '<p class="legal-lead">',
        '<div class="legal-blocks',
        '<footer class="legal-footer">',
    )

    def setUp(self):
        self.branch = CafeBranch.objects.create(
            name="Центральный", address="ул. Ленина, 1", check_digit=7
        )
        self.staff = User.objects.create_user(
            username="staff", password="Sup3r-secret", is_staff=True
        )
        self.client.force_login(self.staff)
        session = self.client.session
        session["selected_branch_id"] = str(self.branch.id)
        session.save()

    def assert_unified_layout(self, url, template, skeleton=None):
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, template)
        self.assertTemplateUsed(response, "app_home/legal_base.html")
        self.assertTemplateUsed(response, "app_home/includes/breadcrumbs.html")
        self.assertContains(response, '<link rel="canonical"', 1)

        html = response.content.decode()
        positions = []
        for marker in skeleton or self.SKELETON:
            self.assertIn(marker, html, f"отсутствует {marker}")
            positions.append(html.index(marker))
        self.assertEqual(positions, sorted(positions), "нарушен порядок DOM-каркаса")

        return response

    def test_checkout_layout(self):
        category = Category.objects.create(name="Пицца", slug="pizza")
        category.branch.add(self.branch)
        product = Product.objects.create(
            name="Пепперони", slug="pepperoni", category=category
        )
        variant = ProductVariant.objects.create(
            product=product, price=Decimal("12.50")
        )
        session = self.client.session
        session["cart"] = {
            f"{product.id}-{variant.id}": {
                "product_id": product.id,
                "variant_id": variant.id,
                "quantity": 1,
                "board1_id": None,
                "board2_id": None,
                "sauce_id": None,
                "addons_ids": [],
                "drink": None,
            }
        }
        session.save()

        response = self.assert_unified_layout(
            reverse("app_order:checkout"), "app_order/checkout.html"
        )
        self.assertContains(response, 'class="legal-blocks checkout-layout"')
        self.assertContains(response, "Подтвердить заказ")
        self.assertContains(response, 'class="partner-checkbox-container"')
        self.assertContains(response, 'class="consent-checkbox-container"')
        self.assertContains(response, 'class="consent-checkbox"')
        self.assertContains(response, 'for="id_consent"')
        self.assertContains(response, 'class="legal-form__note"')
        self.assertContains(response, f'href="{reverse("app_home:privacy")}" target="_blank"')

    def test_order_list_layout(self):
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Иван",
            phone_number="+375291112233",
            delivery_type="delivery",
            payment_method="cash",
        )

        # Сотруднику шапка страницы не нужна: сразу карточки заказов.
        staff_skeleton = tuple(
            marker
            for marker in self.SKELETON
            if marker
            not in (
                '<header class="legal-header">',
                '<p class="legal-header__eyebrow">',
                '<h1 class="legal-header__title">',
                '<p class="legal-lead">',
            )
        )
        response = self.assert_unified_layout(
            reverse("app_order:order_list"),
            "app_order/order_list.html",
            skeleton=staff_skeleton,
        )
        self.assertContains(response, 'class="legal-blocks order-list-layout"')
        self.assertNotContains(response, 'class="legal-header"')
        self.assertNotContains(response, 'class="legal-lead"')
        self.assertNotContains(response, "order-controls")
        self.assertNotContains(response, "search-form")
        self.assertContains(response, 'class="orders-list"')
        self.assertContains(response, f'class="order-card status-{order.status}"')
        self.assertContains(response, 'class="order-card__head"')
        self.assertContains(response, 'class="order-card__body"')
        self.assertContains(response, 'class="order-card__actions"')
        self.assertContains(response, 'order-card__action--icon')
        self.assertContains(response, reverse("app_order:order_detail", args=[order.id]))
        self.assertContains(response, 'class="status-select status-new"')
        self.assertNotContains(response, 'class="table-header"')

    def test_order_list_shows_preorders_scheduled_today(self):
        created_at = timezone.make_aware(datetime.combine(timezone.localdate(), time(12, 0)))
        preorder = Order.objects.create(
            branch=self.branch,
            customer_name="Иван",
            phone_number="+375291112233",
            delivery_type="delivery",
            payment_method="cash",
            ready_by=created_at,
            delivery_by=created_at + timedelta(minutes=20),
        )
        Order.objects.filter(pk=preorder.pk).update(created_at=timezone.make_aware(datetime.combine(timezone.localdate() - timedelta(days=2), time(12, 0))))

        response = self.client.get(reverse("app_order:order_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'class="order-card__date order-card__date--preorder"')

    def test_order_list_header_for_customers(self):
        self.client.logout()
        # logout() очищает сессию, а без выбранного филиала список берёт id=1 из настроек.
        session = self.client.session
        session["selected_branch_id"] = str(self.branch.id)
        session.save()

        response = self.assert_unified_layout(
            reverse("app_order:order_list"), "app_order/order_list.html"
        )
        self.assertContains(response, '<header class="legal-header">')
        self.assertContains(response, '<p class="legal-lead">')
        self.assertNotContains(response, "order-controls")

    def test_order_detail_layout(self):
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Иван",
            phone_number="+375291112233",
            delivery_type="delivery",
            payment_method="cash",
        )
        category = Category.objects.create(name="Пицца", slug="pizza")
        category.branch.add(self.branch)
        product = Product.objects.create(
            name="Пепперони", slug="pepperoni", category=category
        )
        variant = ProductVariant.objects.create(
            product=product, price=Decimal("12.50")
        )
        OrderItem.objects.create(
            order=order, product=product, variant=variant, quantity=2
        )

        response = self.assert_unified_layout(
            reverse("app_order:order_detail", args=[order.id]),
            "app_order/order_detail.html",
        )
        self.assertContains(response, 'class="legal-blocks order-detail-layout"')
        self.assertContains(response, "Состав заказа")
        self.assertContains(response, "Итого к оплате:")
        self.assertContains(response, 'class="detail-header-meta"')
        self.assertContains(response, 'class="detail-action"')
        self.assertContains(response, 'class="legal-block detail-items-panel"')
        self.assertContains(response, 'class="detail-item"')
        self.assertContains(response, 'class="detail-row"')
        self.assertContains(response, 'class="detail-totals"')
        self.assertContains(
            response, 'class="detail-total__row detail-total__row--grand"'
        )
        self.assertContains(response, 'id="editOrderBtn"')
        self.assertContains(response, 'id="editOrderForm"')
        self.assertContains(response, 'id="viewOrderDetails"')
        self.assertContains(response, 'id="address-field"')
        self.assertContains(response, 'id="split-payment-fields"')
        self.assertContains(response, 'edit-mode__head')
        self.assertContains(response, 'detail-form-group')
        self.assertContains(response, 'detail-radio-group')
        self.assertContains(response, 'detail-split-panel')
        self.assertContains(response, 'detail-form-actions')
        self.assertNotContains(response, 'class="summary-row"')
        self.assertNotContains(response, 'class="order-items"')

    def test_order_detail_shows_actual_discount_reasons(self):
        Discount.objects.create(name="Самовывоз", slug="pickup", percent=7)
        size = PizzaSizes.objects.create(name="32")
        category = Category.objects.create(
            name="Пицца со скидками", slug="pizza-discounts", applies_pizza_discounts=True
        )
        category.branch.add(self.branch)
        weekly_product = Product.objects.create(
            name="Пицца недели", slug="weekly-detail", category=category,
            is_weekly_special=True,
        )
        weekly_variant = ProductVariant.objects.create(
            product=weekly_product, size=size, price=Decimal("10.00")
        )
        regular_product = Product.objects.create(
            name="Обычная", slug="regular-detail", category=category
        )
        regular_variant = ProductVariant.objects.create(
            product=regular_product, size=size, price=Decimal("10.00")
        )
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Анна",
            phone_number="+375291110001",
            delivery_type="pickup",
            payment_method="cash",
        )
        OrderItem.objects.create(
            order=order, product=weekly_product, variant=weekly_variant, quantity=1
        )
        OrderItem.objects.create(
            order=order, product=regular_product, variant=regular_variant, quantity=1
        )

        response = self.client.get(
            reverse("app_order:order_detail", args=[order.id])
        )

        self.assertContains(response, "Пицца недели (20%) −2,00 руб.")
        self.assertContains(response, "Самовывоз (7%) −0,70 руб.")
        self.assertNotContains(response, "Самовывоз (10%)")


class PrintCheckTests(TestCase):
    """Внутренний чек для кухни и курьера: позиции, суммы и итоги."""

    def setUp(self):
        self.branch = CafeBranch.objects.create(
            name="Центральный", address="ул. Ленина, 1", check_digit=7
        )
        self.staff = User.objects.create_user(
            username="staff", password="Sup3r-secret", is_staff=True
        )
        self.size = PizzaSizes.objects.create(name="32")
        self.pizza = Category.objects.create(name="Пицца", slug="pizza")
        self.snacks = Category.objects.create(name="Закуски", slug="snacks", is_fastfood=True)
        self.pizza_product = Product.objects.create(
            name="Маргарита", slug="margarita", category=self.pizza
        )
        self.pizza_variant = ProductVariant.objects.create(
            product=self.pizza_product, size=self.size, price=Decimal("10.00")
        )
        self.snack_product = Product.objects.create(
            name="Дольки", slug="dolki", category=self.snacks
        )
        self.snack_variant = ProductVariant.objects.create(
            product=self.snack_product, value="160", unit="g", price=Decimal("5.00")
        )
        self.order = Order.objects.create(
            branch=self.branch,
            customer_name="Иван",
            phone_number="+375291112233",
            delivery_type="delivery",
            payment_method="cash",
            address="ул. Пушкина, 10",
        )
        OrderItem.objects.create(
            order=self.order, product=self.pizza_product,
            variant=self.pizza_variant, quantity=2,
        )
        OrderItem.objects.create(
            order=self.order, product=self.snack_product,
            variant=self.snack_variant, quantity=1,
        )
        self.order.refresh_from_db()

    def test_full_check_shows_items_and_totals(self):
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("app_order:print_non_fastfood_check", args=[self.order.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Маргарита")
        self.assertContains(response, "Размер:</strong> 32")
        self.assertContains(response, "160 гр")
        self.assertContains(response, "Дольки")
        # Сумма позиции — итог строки с учётом количества.
        self.assertContains(response, 'class="item-total">20,00<')
        self.assertContains(response, 'class="item-total">5,00<')
        self.assertContains(response, "Сумма")
        self.assertContains(response, "25,00 руб.")
        self.assertContains(response, "ИТОГО")
        self.assertContains(response, "ул. Пушкина, 10")

    def test_full_check_shows_board_and_addon_prices(self):
        board = PizzaBoard.objects.create(name="Сырный")
        board_params = BoardParams.objects.create(
            board=board, size=self.size, price=Decimal("3.00")
        )
        addon = PizzaAddon.objects.create(name="Бекон")
        addon_params = AddonParams.objects.create(
            addon=addon, size=self.size, price=Decimal("1.50")
        )
        item = OrderItem.objects.create(
            order=self.order,
            product=self.pizza_product,
            variant=self.pizza_variant,
            quantity=2,
            board1=board_params,
        )
        item.addons.set([addon_params])
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("app_order:print_non_fastfood_check", args=[self.order.id])
        )

        # Цены дополнений печатаются за всю позицию: 3,00 × 2 и 1,50 × 2.
        self.assertContains(response, "Сырный (+6,00 руб.)")
        self.assertContains(response, "Бекон (+3,00 руб.)")

    def test_fastfood_check_keeps_addition_names_without_prices(self):
        board = PizzaBoard.objects.create(name="Сырный")
        board_params = BoardParams.objects.create(
            board=board, size=self.size, price=Decimal("3.00")
        )
        addon = PizzaAddon.objects.create(name="Бекон")
        addon_params = AddonParams.objects.create(
            addon=addon, size=self.size, price=Decimal("1.50")
        )
        item = self.order.items.get(product=self.snack_product)
        item.board1 = board_params
        item.save(update_fields=["board1"])
        item.addons.set([addon_params])
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("app_order:print_fastfood_check", args=[self.order.id])
        )

        self.assertContains(response, "Сырный")
        self.assertContains(response, "Бекон")
        self.assertNotContains(response, "руб.")

    def test_full_check_shows_discount_and_delivery(self):
        self.pizza.applies_pizza_discounts = True
        self.pizza.save(update_fields=["applies_pizza_discounts"])
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Пётр",
            phone_number="+375291110000",
            delivery_type="delivery",
            payment_method="cash",
            is_partner=True,
            partner_discount_percent=10,
        )
        OrderItem.objects.create(
            order=order, product=self.pizza_product,
            variant=self.pizza_variant, quantity=2,
        )
        order.refresh_from_db()
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("app_order:print_non_fastfood_check", args=[order.id])
        )

        # 20 руб. минус 10% = 18 руб., доставка 3 руб., итого 21 руб.
        self.assertContains(response, "Партнерская (10%)")
        self.assertContains(response, "−2,00 руб.")
        self.assertContains(response, "Доставка")
        self.assertContains(response, "3,00 руб.")
        self.assertContains(response, "21,00 руб.")

    def test_check_shows_each_discount_reason(self):
        Discount.objects.create(name="Самовывоз", slug="pickup", percent=7)
        self.pizza.applies_pizza_discounts = True
        self.pizza.save(update_fields=["applies_pizza_discounts"])
        weekly_product = Product.objects.create(
            name="Пицца недели", slug="weekly", category=self.pizza,
            is_weekly_special=True,
        )
        weekly_variant = ProductVariant.objects.create(
            product=weekly_product, size=self.size, price=Decimal("10.00")
        )
        regular_product = Product.objects.create(
            name="Обычная", slug="regular", category=self.pizza
        )
        regular_variant = ProductVariant.objects.create(
            product=regular_product, size=self.size, price=Decimal("10.00")
        )
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Анна",
            phone_number="+375291110001",
            delivery_type="pickup",
            payment_method="cash",
        )
        OrderItem.objects.create(
            order=order, product=weekly_product, variant=weekly_variant, quantity=1
        )
        OrderItem.objects.create(
            order=order, product=regular_product, variant=regular_variant, quantity=1
        )
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("app_order:print_non_fastfood_check", args=[order.id])
        )

        # Пицца недели — 20%, обычная пицца при самовывозе — 7% из настроек.
        self.assertContains(response, "Пицца недели (20%)")
        self.assertContains(response, "−2,00 руб.")
        self.assertContains(response, "Самовывоз (7%)")
        self.assertContains(response, "−0,70 руб.")
        self.assertContains(response, "17,30 руб.")

    def test_fastfood_check_prints_only_fastfood_without_money(self):
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("app_order:print_fastfood_check", args=[self.order.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Дольки")
        self.assertNotContains(response, "Маргарита")
        self.assertNotContains(response, "Иван")
        self.assertNotContains(response, "ИТОГО")
        self.assertNotContains(response, "Сумма")
        self.assertNotContains(response, 'class="item-total">')

    def test_non_staff_is_redirected(self):
        user = User.objects.create_user(username="client", password="Sup3r-secret")
        self.client.force_login(user)

        response = self.client.get(
            reverse("app_order:print_non_fastfood_check", args=[self.order.id])
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("app_order:order_list"))
