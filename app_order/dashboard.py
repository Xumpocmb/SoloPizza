"""Данные для дашборда: выручка, заказы, клиенты и ассортимент.

Все показатели считаются из тех же заказов, что и остальная статистика:
оплаченные и не отменённые заказы за выбранный период. Период «неделя» —
последние 7 дней включая сегодня, «месяц» — последние 30 дней.

Дашборд рассчитан на СММ и маркетинг: кроме выручки он показывает, как
получают и оплачивают заказы, откуда они приходят, кто заказывает повторно,
сколько денег уходит на скидки и что чаще всего добавляют к заказу.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from app_order import statistics
from app_order.models import DiscountCache, Order, OrderItem

PERIODS = {
    "week": 7,
    "month": 30,
}
DEFAULT_PERIOD = "week"

# Девять самых продаваемых товаров и десятый сектор — все остальные.
TOP_PRODUCTS = 9
# Сколько добавок и соусов показывать на графике.
TOP_EXTRAS = 9

WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
HOURS = list(range(24))


def resolve_period(period: str | None) -> str:
    """Приводит параметр периода к одному из поддерживаемых значений."""
    return period if period in PERIODS else DEFAULT_PERIOD


def period_bounds(period: str | None) -> tuple[str, date, date]:
    """Возвращает период и границы его дней включительно."""
    period = resolve_period(period)
    end = timezone.localdate()
    start = end - timedelta(days=PERIODS[period] - 1)
    return period, start, end


def _days_between(start: date, end: date) -> list[date]:
    days = []
    current = start
    while current <= end:
        days.append(current)
        current += timedelta(days=1)
    return days


def _money(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01")))


def _percent(part: int, total: int) -> float:
    return round(part / total * 100, 1) if total else 0.0


def _delta(current: float, previous: float) -> dict | None:
    """Изменение показателя к прошлому периоду в процентах; None — сравнивать не с чем."""
    if not previous:
        return None
    change = (current - previous) / previous * 100
    return {
        "percent": abs(round(change, 1)),
        "direction": "up" if change >= 0 else "down",
    }


def _revenue_series(orders, start: date, end: date) -> dict:
    """Выручка, количество заказов и средний чек по каждому дню периода."""
    revenue = defaultdict(lambda: Decimal("0.00"))
    counts = defaultdict(int)

    for order in orders:
        day = timezone.localtime(order.created_at).date()
        revenue[day] += order.total_price
        counts[day] += 1

    days = _days_between(start, end)
    labels = [day.strftime("%d.%m") for day in days]
    revenues = [_money(revenue[day]) for day in days]
    order_counts = [counts[day] for day in days]
    average_checks = [
        round(revenues[index] / order_counts[index], 2) if order_counts[index] else 0.0
        for index in range(len(days))
    ]

    return {
        "labels": labels,
        "revenue": revenues,
        "orders": order_counts,
        "average_check": average_checks,
    }


def _purchases_matrix(orders) -> dict:
    """Матрица 7×24: сколько заказов приходится на день недели и час."""
    matrix = [[0 for _ in HOURS] for _ in WEEKDAYS]

    for order in orders:
        local = timezone.localtime(order.created_at)
        matrix[local.isoweekday() - 1][local.hour] += 1

    return {
        "weekdays": WEEKDAYS,
        "hours": HOURS,
        "matrix": matrix,
        "max": max((count for row in matrix for count in row), default=0),
    }


def _distribution(orders, attr: str, choices) -> dict:
    """Распределение заказов по значению поля в порядке объявления choices."""
    counts = Counter(getattr(order, attr) for order in orders)
    labels = []
    values = []
    for value, label in choices:
        if counts.get(value):
            labels.append(str(label))
            values.append(counts[value])
    return {"labels": labels, "values": values}


def _customer_key(order):
    """Ключ клиента для повторных заказов: телефон, иначе аккаунт или гостевая сессия."""
    if order.phone_number:
        return ("phone", order.phone_number.strip())
    if order.user_id:
        return ("user", order.user_id)
    if order.guest_token:
        return ("guest", order.guest_token)
    if order.session_key:
        return ("session", order.session_key)
    return ("order", order.pk)


def _customers(orders) -> dict:
    """Уникальные клиенты и доля заказов от тех, кто за период заказал 2+ раза."""
    if not orders:
        return {"unique": 0, "orders_per_customer": 0.0, "repeat_share": 0.0}

    counts = Counter(_customer_key(order) for order in orders)
    repeat_orders = sum(count for count in counts.values() if count > 1)

    return {
        "unique": len(counts),
        "orders_per_customer": round(len(orders) / len(counts), 2),
        "repeat_share": _percent(repeat_orders, len(orders)),
    }


def _discounts(orders) -> dict:
    """Сколько денег ушло на скидки и в какой доле заказов они были."""
    discounted = [order for order in orders if order.discount_amount and order.discount_amount > 0]
    amount = sum((order.discount_amount for order in discounted), Decimal("0.00"))

    return {
        "amount": _money(amount),
        "orders": len(discounted),
        "share": _percent(len(discounted), len(orders)),
    }


def _revenue_by_weekday(orders) -> dict:
    """Средний чек по дням недели: когда заказывают дороже."""
    totals = defaultdict(lambda: Decimal("0.00"))
    counts = defaultdict(int)

    for order in orders:
        weekday = timezone.localtime(order.created_at).isoweekday() - 1
        totals[weekday] += order.total_price
        counts[weekday] += 1

    values = [
        round(_money(totals[index]) / counts[index], 2) if counts[index] else 0.0
        for index in range(len(WEEKDAYS))
    ]
    order_counts = [counts[index] for index in range(len(WEEKDAYS))]

    return {"labels": WEEKDAYS, "values": values, "orders": order_counts}


def _load_items(orders) -> list[OrderItem]:
    """Позиции всех заказов одним запросом: добавки и категории нужны нескольким графикам."""
    return list(
        OrderItem.objects.filter(order__in=orders)
        .select_related(
            "order",
            "product__category",
            "variant__size",
            "board1",
            "board2",
            "sauce",
        )
        .prefetch_related("addons__addon")
    )


def _item_calculations(items) -> list[tuple[OrderItem, dict]]:
    """Итоги позиций с общим кэшем скидок, чтобы не ходить в базу на каждую строку."""
    discounts = DiscountCache()
    return [(item, item.calculate_item_total(discounts=discounts)) for item in items]


def _products_share(calculated) -> dict:
    """Топ-9 товаров по проданному количеству и сектор «Остальные»."""
    quantities = defaultdict(int)
    names = {}

    for item, _ in calculated:
        quantities[item.product_id] += item.quantity
        names[item.product_id] = item.product.name

    ranked = sorted(quantities.items(), key=lambda pair: (-pair[1], names[pair[0]]))

    if len(ranked) > TOP_PRODUCTS:
        top = ranked[:TOP_PRODUCTS]
        rest = sum(quantity for _, quantity in ranked[TOP_PRODUCTS:])
        labels = [names[product_id] for product_id, _ in top] + ["Остальные"]
        values = [quantity for _, quantity in top] + [rest]
    else:
        labels = [names[product_id] for product_id, _ in ranked]
        values = [quantity for _, quantity in ranked]

    return {"labels": labels, "values": values}


def _products_revenue(calculated) -> dict:
    """Топ-9 товаров по выручке (с бортами и добавками) и «Остальные»."""
    revenue = defaultdict(lambda: Decimal("0.00"))
    names = {}

    for item, calculation in calculated:
        revenue[item.product_id] += calculation["final_total"]
        names[item.product_id] = item.product.name

    ranked = sorted(revenue.items(), key=lambda pair: (-pair[1], names[pair[0]]))

    if len(ranked) > TOP_PRODUCTS:
        top = ranked[:TOP_PRODUCTS]
        rest = sum((value for _, value in ranked[TOP_PRODUCTS:]), Decimal("0.00"))
        labels = [names[product_id] for product_id, _ in top] + ["Остальные"]
        values = [_money(value) for _, value in top] + [_money(rest)]
    else:
        labels = [names[product_id] for product_id, _ in ranked]
        values = [_money(value) for _, value in ranked]

    return {"labels": labels, "values": values}


def _extras_share(calculated) -> dict:
    """Топ добавок и соусов: что чаще всего берут к заказу (для апселла)."""
    counts = Counter()

    for item, _ in calculated:
        for addon in item.addons.all():
            counts[addon.addon.name] += item.quantity
        if item.sauce_id:
            counts[f"Соус «{item.sauce.name}»"] += item.quantity

    ranked = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:TOP_EXTRAS]

    return {"labels": [name for name, _ in ranked], "values": [count for _, count in ranked]}


def _categories_share(calculated) -> dict:
    """Распределение проданного количества по категориям товаров."""
    quantities = defaultdict(int)

    for item, _ in calculated:
        quantities[item.product.category.name] += item.quantity

    ranked = sorted(quantities.items(), key=lambda pair: (-pair[1], pair[0]))

    return {
        "labels": [name for name, _ in ranked],
        "values": [quantity for _, quantity in ranked],
    }


def _previous_period(period: str, start: date) -> tuple[date, date]:
    """Границы такого же по длине периода перед текущим."""
    span = PERIODS[period]
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=span - 1)
    return previous_start, previous_end


def _comparison(period: str, start: date, summary: dict) -> dict:
    """Изменение выручки, заказов и среднего чека к предыдущему периоду."""
    previous_start, previous_end = _previous_period(period, start)
    prices = list(
        statistics.get_orders(previous_start, previous_end).values_list("total_price", flat=True)
    )
    previous_revenue = sum(prices, Decimal("0.00"))
    previous_orders = len(prices)
    previous_average = (
        round(_money(previous_revenue) / previous_orders, 2) if previous_orders else 0.0
    )

    return {
        "start_label": previous_start.strftime("%d.%m.%Y"),
        "end_label": previous_end.strftime("%d.%m.%Y"),
        "revenue": _delta(summary["revenue"], _money(previous_revenue)),
        "orders": _delta(summary["orders"], previous_orders),
        "average_check": _delta(summary["average_check"], previous_average),
    }


def build_dashboard(period: str | None = None) -> dict:
    """Собирает все данные дашборда за выбранный период."""
    period, start, end = period_bounds(period)
    orders = list(statistics.get_orders(start, end))

    total_revenue = sum((order.total_price for order in orders), Decimal("0.00"))
    total_orders = len(orders)
    summary = {
        "revenue": _money(total_revenue),
        "orders": total_orders,
        "average_check": (
            round(_money(total_revenue) / total_orders, 2) if total_orders else 0.0
        ),
    }

    calculated = _item_calculations(_load_items(orders))

    return {
        "period": period,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "start_label": start.strftime("%d.%m.%Y"),
        "end_label": end.strftime("%d.%m.%Y"),
        "summary": summary,
        "comparison": _comparison(period, start, summary),
        "revenue": _revenue_series(orders, start, end),
        "purchases": _purchases_matrix(orders),
        "delivery": _distribution(orders, "delivery_type", Order.DELIVERY_CHOICES),
        "payments": _distribution(orders, "payment_method", Order.PAYMENT_CHOICES),
        "sources": _distribution(orders, "source", Order.SOURCE_CHOICES),
        "customers": _customers(orders),
        "discounts": _discounts(orders),
        "weekday_check": _revenue_by_weekday(orders),
        "products": _products_share(calculated),
        "products_revenue": _products_revenue(calculated),
        "extras": _extras_share(calculated),
        "categories": _categories_share(calculated),
    }
