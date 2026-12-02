"""Загрузка фикстур без пересчёта итогов заказов на каждой позиции.

`loaddata` сохраняет позиции заказа с ``raw=True``, но сигнал m2m_changed для
добавок всё равно срабатывает и на каждую строку пересчитывает заказ. На базе
прода это 14 000+ позиций, поэтому загрузка идёт внутри
``suspended_order_totals()``, а итоги берутся из фикстуры как есть.

После загрузки на PostgreSQL сбрасываются последовательности: ``loaddata``
вставляет явные первичные ключи и не двигает счётчики, из-за чего первая же
новая запись падает с ``duplicate key value violates unique constraint``.
"""

from django.apps import apps
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.core.management.color import no_style
from django.db import connections

from app_order.models import suspended_order_totals

# Модели, по которым полезно сверить результат загрузки с исходной базой.
REPORT_MODELS = [
    ("auth", "User"),
    ("app_catalog", "Product"),
    ("app_catalog", "ProductVariant"),
    ("app_order", "Order"),
    ("app_order", "OrderItem"),
    ("app_home", "Feedback"),
    ("app_home", "VacancyApplication"),
    ("app_reviews", "Review"),
    ("app_cart", "Cart"),
    ("app_cart", "CartItem"),
]


class Command(BaseCommand):
    help = "Загружает фикстуры с отключённым пересчётом итогов и сбрасывает последовательности PostgreSQL."

    def add_arguments(self, parser):
        parser.add_argument("fixtures", nargs="+", help="Пути к файлам фикстур в порядке загрузки")
        parser.add_argument("--database", default="default", help="Алиас базы данных (по умолчанию default)")
        parser.add_argument(
            "--skip-sequences",
            action="store_true",
            help="Не сбрасывать последовательности после загрузки",
        )
        parser.add_argument("--no-report", action="store_true", help="Не печатать количество загруженных записей")

    def handle(self, *args, **options):
        fixtures = options["fixtures"]
        database = options["database"]

        with suspended_order_totals():
            call_command("loaddata", *fixtures, database=database, verbosity=1)

        if not options["skip_sequences"]:
            self._reset_sequences(database)

        if not options["no_report"]:
            self._report(database)

    def _reset_sequences(self, database):
        connection = connections[database]
        if connection.vendor != "postgresql":
            return

        models = [model for model in apps.get_models() if not model._meta.proxy and not model._meta.swapped]
        statements = connection.ops.sequence_reset_sql(no_style(), models)
        if not statements:
            return

        with connection.cursor() as cursor:
            for sql in statements:
                cursor.execute(sql)

        self.stdout.write(self.style.SUCCESS(f"Последовательности сброшены: {len(statements)} шт."))

    def _report(self, database):
        self.stdout.write("")
        self.stdout.write("Загружено записей:")
        for app_label, model_name in REPORT_MODELS:
            try:
                model = apps.get_model(app_label, model_name)
            except LookupError:
                continue
            count = model._default_manager.using(database).count()
            self.stdout.write(f"  {app_label}.{model_name}: {count}")
