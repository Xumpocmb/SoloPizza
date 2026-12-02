"""Тесты переноса фикстур: ссылки на права по id и права групп после загрузки."""

import json
import os
import tempfile
from io import StringIO

from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import TestCase

from app_order.management.commands.load_fixtures import strip_permission_refs

USER_FIELDS = {
    "password": "pbkdf2_sha256$000000$test$test",
    "last_login": None,
    "is_superuser": False,
    "username": "accountant",
    "first_name": "",
    "last_name": "",
    "email": "",
    "is_staff": False,
    "is_active": True,
    "date_joined": "2026-01-01T00:00:00Z",
    "user_permissions": [5],
}


def write_fixture(testcase, payload):
    handle, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(handle, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    testcase.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
    return path


class StripPermissionRefsTests(TestCase):
    def test_strips_group_and_user_permission_refs(self):
        path = write_fixture(
            self,
            [
                {"model": "auth.group", "pk": 1, "fields": {"name": "СММ", "permissions": [230]}},
                {"model": "auth.user", "pk": 1, "fields": dict(USER_FIELDS)},
            ],
        )

        cleaned, stripped = strip_permission_refs(path)
        self.assertTrue(stripped)
        self.assertNotEqual(cleaned, path)
        self.addCleanup(lambda: os.path.exists(cleaned) and os.unlink(cleaned))

        with open(cleaned, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data[0]["fields"]["permissions"], [])
        self.assertEqual(data[1]["fields"]["user_permissions"], [])

    def test_returns_original_path_when_nothing_to_strip(self):
        path = write_fixture(self, [{"model": "auth.group", "pk": 1, "fields": {"name": "x", "permissions": []}}])
        cleaned, stripped = strip_permission_refs(path)
        self.assertFalse(stripped)
        self.assertEqual(cleaned, path)

    def test_unknown_permission_ids_do_not_break_load(self):
        path = write_fixture(
            self,
            [{"model": "auth.group", "pk": 101, "fields": {"name": "Группа из фикстуры", "permissions": [999999]}}],
        )

        out = StringIO()
        call_command("load_fixtures", path, "--no-report", stdout=out)

        group = Group.objects.get(name="Группа из фикстуры")
        self.assertEqual(group.permissions.count(), 0)
        self.assertIn("ссылки на права убраны", out.getvalue())


class EmployeeGroupsAfterLoadTests(TestCase):
    def test_load_restores_employee_group_permissions(self):
        group = Group.objects.get(name="СММ")
        group.permissions.clear()
        self.assertEqual(group.permissions.count(), 0)

        path = write_fixture(
            self,
            [{"model": "auth.group", "pk": group.pk, "fields": {"name": "СММ", "permissions": []}}],
        )

        call_command("load_fixtures", path, "--no-report", stdout=StringIO())

        permission = Permission.objects.get(content_type__app_label="app_order", codename="can_view_dashboard")
        self.assertEqual(list(group.permissions.all()), [permission])
