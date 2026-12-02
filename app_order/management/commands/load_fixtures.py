"""Загрузка фикстур без пересчёта итогов заказов на каждой позиции.

`loaddata` сохраняет позиции заказа с ``raw=True``, но сигнал m2m_changed для
добавок всё равно срабатывает и на каждую строку пересчитывает заказ. На базе
прода это 14 000+ позиций, поэтому загрузка идёт внутри
``suspended_order_totals()``, а итоги берутся из фикстуры как есть.

Ссылки на ``auth.permission`` из фикстуры убираются: в базе, созданной
миграциями с нуля, номера прав не совпадают с номерами в старой базе, где они
копились по мере установки приложений. Права групп сотрудников после загрузки
выставляются заново из кода (``app_order.apps.EMPLOYEE_GROUPS``), персональные
права пользователей назначаются в админке вручную.

После загрузки на PostgreSQL сбрасываются последовательности: ``loaddata``
вставляет явные первичные ключи и не двигает счётчики, из-за чего первая же
новая запись падает с ``duplicate key value violates unique constraint``.
"""

import json
import os
import tempfile

from django.apps import apps as global_apps
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.core.management.color import no_style
from django.db import connections

from app_order.apps import create_employee_groups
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

# Поля-ссылки на auth.permission, которые нельзя переносить по первичному ключу.
PERMISSION_FIELDS = {
    "auth.group": "permissions",
    "auth.user": "user_permissions",
}


def strip_permission_refs(path):
    """Убирает из JSON-фикстуры ссылки на права по id.

    Возвращает ``(путь, были_ли_изменения)``. Если ссылок нет или файл не JSON,
    возвращается исходный путь, чтобы не делать лишнюю копию.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return path, False

    if not isinstance(data, list):
        return path, False

    stripped = False
    for obj in data:
        field = PERMISSION_FIELDS.get(obj.get("model"))
        if field and obj.get("fields", {}).get(field):
            obj["fields"][field] = []
            stripped = True

    if not stripped:
        return path, False

    directory = os.path.dirname(os.path.abspath(path))
    handle, tmp_path = tempfile.mkstemp(suffix=".json", dir=directory)
    with os.fdopen(handle, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    return tmp_path, True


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
        temporary = []

        prepared = []
        for path in fixtures:
            clean_path, stripped = strip_permission_refs(path)
            if stripped:
                temporary.append(clean_path)
                self.stdout.write(
                    self.style.WARNING(f"{path}: ссылки на права убраны, права групп выставит команда после загрузки")
                )
            prepared.append(clean_path)
        fixtures = prepared

        try:
            with suspended_order_totals():
                call_command("loaddata", *fixtures, database=database, verbosity=1)
        finally:
            for path in temporary:
                if os.path.exists(path):
                    os.unlink(path)

        if not options["skip_sequences"]:
            self._reset_sequences(database)

        self._restore_employee_groups(database)

        if not options["no_report"]:
            self._report(database)

    def _reset_sequences(self, database):
        connection = connections[database]
        if connection.vendor != "postgresql":
            return

        models = [model for model in global_apps.get_models() if not model._meta.proxy and not model._meta.swapped]
        statements = connection.ops.sequence_reset_sql(no_style(), models)
        if not statements:
            return

        with connection.cursor() as cursor:
            for sql in statements:
                cursor.execute(sql)

        self.stdout.write(self.style.SUCCESS(f"Последовательности сброшены: {len(statements)} шт."))

    def _restore_employee_groups(self, database):
        """Возвращает права группам сотрудников: фикстура приносит их пустыми."""
        create_employee_groups(
            sender=global_apps.get_app_config("app_order"),
            apps=global_apps,
            using=database,
        )
        self.stdout.write(self.style.SUCCESS("Права групп сотрудников выставлены из кода"))

    def _report(self, database):
        self.stdout.write("")
        self.stdout.write("Загружено записей:")
        for app_label, model_name in REPORT_MODELS:
            try:
                model = global_apps.get_model(app_label, model_name)
            except LookupError:
                continue
            count = model._default_manager.using(database).count()
            self.stdout.write(f"  {app_label}.{model_name}: {count}")
